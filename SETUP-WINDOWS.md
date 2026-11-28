# Windows setup (for Claude Code on the Windows laptop)

This guide is written for Claude Code running on a Windows laptop. It sets up automatic switching between the owner's Claude accounts (Part A), then ports this dashboard to Windows and runs it (Part B). Claude does the work; the owner only answers questions and does browser sign-ins. Use PowerShell (from Git Bash, run commands through `powershell -NoProfile -Command "..."`). Read `README.md` before changing code.

## Hard rules

- **Git:** work on a branch named `windows`, and commit only there. `git push origin windows` is allowed; never push to `master` or any other branch, never force-push, never open or merge pull requests.
- No deploys and no access to any server.
- Keep macOS working: add Windows code paths beside the Mac ones (`sys.platform == 'win32'`). Don't remove or rewrite the Mac code.
- Never type a password, code or token. Each sign-in (Claude accounts, GitHub) is the owner's, in the browser.
- Save the Claude account that is signed in now **first** (step A2), before any other sign-in. Otherwise it is lost.
- Never run `/logout`, `claude auth logout` or `/usage`. Don't add anything else that checks usage, because Anthropic allows only about 30 usage checks an hour per account.
- Install exactly `claude-swap==0.29.0` and never upgrade it. The code checks this version. Don't import accounts from another machine (`cswap import`); every account gets a fresh sign-in here.
- Only one thing rotates accounts on this laptop at a time.
- Keep the dashboard's safety rules: it listens on 127.0.0.1 only, keeps its anti-CSRF token and Origin/Host checks, uses fixed command argument lists (never a shell string), and never sends credential values to the browser.
- Ask before installing anything other than uv, Claude Swap, Python packages and Node.js LTS (`winget install OpenJS.NodeJS.LTS`).
- Stop processes only by exact PID, after checking with `Get-Process`. Never kill by name.
- Don't change anything else on this laptop.

## Part A: accounts

1. **Check what is there.** Report the versions of `claude`, `git`, `uv` and `cswap`. If `uv` is missing: `powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"`. Then run `uv tool install claude-swap==0.29.0`. If `%USERPROFILE%\.local\bin` isn't on PATH, run `uv tool update-shell` and use full paths for the rest of this session. Note which Claude config folder this laptop uses: `CLAUDE_CONFIG_DIR` if set, otherwise `%USERPROFILE%\.claude`.

2. **Save the current account.** Run `cswap add`, then `cswap list`, and tell the owner which email it saved. If `cswap list` already shows several accounts, skip to A4.

3. **Add the other accounts, one at a time.** Ask the owner how many there are. For each one:
   - Open a separate window, so your own session isn't waiting on it: `Start-Process powershell -ArgumentList '-NoExit','-Command','claude auth login --claudeai'`
   - Ask the owner to sign in in the browser as the next account and tell you when it says they're logged in.
   - Run `cswap add`, then `cswap list`, and confirm a new email was added. If it's a repeat, say so and try that account again.

   Each sign-in also moves your own session onto that account. That's expected.

4. **Same switching rules as the Mac.**
   ```
   cswap config set autoswitch.strategy priority-consume-first
   cswap config set autoswitch.threshold 90
   cswap config set autoswitch.weeklyThreshold 98
   ```
   Show the owner the `cswap list` numbers and emails, and ask which accounts are Max and which are Ultra. Then run `cswap priority <N> 100` for Max and `cswap priority <N> 0` for Ultra. Show `cswap priority`.

Don't start `cswap auto`. The dashboard does the rotating (Part B). If Part B can't be finished, fall back as described at the end.

## Part B: dashboard

On the Mac, this dashboard runs in Docker plus a macOS-only helper (`native_bridge.py`) that uses the Keychain, `launchctl`, `ps` and CodexBar. None of that exists here. Run it natively, without Docker or the bridge: `server.py` already has a mode without `CLAUDE_POOL_BRIDGE_URL`, where it does its own work. Run `git checkout -b windows` first.

1. **Claude Swap launcher.** `pool_launcher.py` patches Keychain names, which only exist on macOS. On Windows skip only those lines. Keep the version check, the trust-extension patch for 429s and `live_usage.install()`. `server.CSWAP` must run this launcher with Claude Swap's own Python (find it under `uv tool dir`), never plain `cswap`.

2. **Config folder.** Wherever the Mac code uses `~/.claude-cli-pool` (`server.POOL`, the sign-in flow), use this laptop's config folder from A1.

3. **`live_usage.py`:** find `claude` with `shutil.which`, not `~/.local/bin/claude`.

4. **Rotation inside the dashboard,** like the Mac's Docker `rotation` worker. A background thread in the server calls `cswap auto --once --json` every 60 seconds (logic in `native_bridge.rotate()` and `workers.py`), writes the events to the rotation log and honours the existing pause marker during sign-ins. Replace the `launchctl` pause and resume calls with that thread's pause. If a Task Scheduler task named `cswap auto` exists from an earlier setup, show it to the owner, then remove it.

5. **Cost history.** CodexBar is macOS-only. Look at how the server and the frontend use `fetch_cost()`. If the API-equivalent cost can be worked out from the local log scan (`activity.py`) with prices already in the code, do that. Otherwise keep the token charts and label cost "Not available on this laptop". Don't install CodexBar alternatives without asking.

6. **Chats view.** `chats.py` reads Claude Desktop's macOS processes and folders. Ask the owner whether they use Claude Desktop on this laptop. If not, hide the Chats view on Windows. If yes, explain what porting it would take before starting.

7. **Data folder:** `%LOCALAPPDATA%\claude-usage-dashboard`. `chmod` calls must not fail on Windows.

8. **Connect account.** It runs `claude auth login --claudeai` and then `cswap add`. Make it use the config folder from A1 and open the browser on Windows. Test it once with the owner: they sign in to one existing account again, and it must update that account, not create a duplicate.

9. **Build and run.** Install Node.js LTS if it's missing, then run `npm ci` and `npm run build` in `frontend\`. The server serves `frontend\dist` as the Docker image does. Start it and open http://127.0.0.1:8080 in the owner's browser. Every account card must show a reading. Within 2 minutes the rotation log must show a `switch` or `no-switch` decision.

10. **Start at sign-in.** Register a Task Scheduler task named `Claude usage dashboard` that runs the server hidden at the owner's logon (a `.vbs` wrapper with window style 0, or `pythonw.exe`), as the owner, with no admin rights. On failure, restart every 1 minute, up to 999 times. Log to the data folder. Start it with `schtasks /Run` and check that exactly one server process is running.

11. **Tests.** Run the Python tests (`python -m unittest discover -p "test_*.py" -v` with Claude Swap's Python) and the frontend tests. Fix what your changes broke. Tests that only make sense on macOS may be skipped on Windows with a reason. Add tests for the new Windows paths. No network calls in tests.

12. **Finish.** Add a "Windows" section to `README.md` (how it runs, what's missing compared to the Mac, how to restart it). Commit on `windows`, then `git push origin windows`. Tell the owner in plain words:
    - the dashboard link, and whether every account shows a reading
    - that rotation runs inside the dashboard and no other rotation is running
    - what works differently from the Mac, and what is missing (cost? Chats?)
    - test results, and anything that failed or was skipped

## Fallback if Part B can't be finished

Tell the owner what blocked it. So that accounts still rotate, offer this, and set it up only on their yes. Make `%USERPROFILE%\.claude-swap-backup\cswap-auto.vbs`, which hidden-launches `cmd /c "<full path to cswap.exe>" auto >> "%USERPROFILE%\.claude-swap-backup\cswap-auto.log" 2>&1` (`WScript.Shell` `.Run`, window style 0, no wait). Register a logon task named `cswap auto` that runs `wscript.exe "<that .vbs>"`. Start it, and after about 2 minutes check the log and that exactly one `cswap auto` process runs. Remove this task once the dashboard's own rotation works.
