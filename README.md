# Codex Watchdog

**Version 0.1.2 (Beta)**

A small, local Python utility that monitors a selected Codex conversation and attempts to resume its unfinished task after a confirmed usage-limit failure and quota reset. It does not bypass usage limits, switch accounts, or purchase credits.

## Features

- Lists recent local Codex sessions, or accepts an explicit thread ID.
- Monitors the latest turn and checks reported rolling usage windows.
- Waits until the official Codex interface reports available quota before attempting to resume the same thread.
- Stops on normal completion, unrelated errors, or requests for human input or approval.
- Uses Python's standard library; no pip dependencies or separate watchdog login.

## Requirements

- Python 3.9 or later.
- The official [Codex CLI](https://github.com/openai/codex) installed and authenticated using ChatGPT.
- An existing local OpenAI Codex conversation with an accessible project directory.
- A computer that remains awake while the watchdog runs.

The initial version was tested for local session discovery, quota detection and reset-time reporting on Windows with Codex CLI 0.173.0. Automatic resumption after an actual quota reset has not yet been verified end to end. Other operating systems and CLI versions are not certified compatible.

## Quick start (Windows PowerShell)

Download or clone this repository. Open PowerShell in its directory and check the prerequisites:

```powershell
python --version
codex --version
codex login status
```

If necessary, use `codex login` to sign in through the official Codex CLI. The watchdog never asks for your password or an API key.

First run in read-only monitoring mode:

```powershell
python codex_watchdog.py --dry-run
```

Select the session you want to monitor. Dry-run mode never sends a continuation message. It can remain active until the quota becomes available.

To enable resumption, stop the dry run with Ctrl+C, then run:

```powershell
python codex_watchdog.py
```

Select the conversation and type `YES` to authorize unattended project edits. Keep the computer awake and the terminal running. Press Ctrl+C to stop the watchdog; check Codex separately before restarting because an already submitted turn may still have side effects.

Optional arguments:

```powershell
python codex_watchdog.py --help
python codex_watchdog.py --thread YOUR_THREAD_ID --dry-run
python codex_watchdog.py --codex "C:\path\to\codex.exe" --dry-run
```

## Privacy and safety

The Python script does not read authentication files, collect credentials, or implement a network client. It launches the local official Codex executable and communicates through its app-server JSON-RPC interface. Codex itself handles authentication and communicates with OpenAI. Session titles, identifiers and local project paths are printed in the terminal. Do not share screenshots containing sensitive information.

The watchdog rejects server requests for approval or user input. Resumed turns request workspace-write sandboxing and restricted network access. Codex can nevertheless modify project files; review the original task, maintain backups or version control, and do not use the watchdog for unattended sensitive operations. Fully quit Codex Desktop and other clients that own the selected thread before starting the watchdog. Do not reopen the thread until the watchdog finishes. This is an unofficial utility, not an OpenAI product or a security-audited application.

## Known limitations

- Duplicate thread IDs are filtered from the session list.
- Temporary connection failures before submission are retried with bounded backoff. Ambiguous submissions are not automatically repeated.
- The utility requires compatible local app-server methods and response formats; changes in Codex may break it.
- No automatic resume is attempted after ordinary task completion or an unrecognized failure. If a quota reset cannot be verified, it stops or continues waiting instead of guessing.
- Version 0.1.1 passed 10 offline simulated regression tests. Live end-to-end resumption after an actual quota reset remains unverified. Use dry-run mode first.

## Diagnostic log (v0.1.1)

By default, the watchdog records local timestamps, quota percentages, controlled status messages and sanitized error categories in `~/.codex-watchdog/watchdog.log`. It does not record conversation content, account credentials, session IDs, project paths or raw server responses. The log stays on your computer and survives shutdown. It is not uploaded. Disable logging with `--no-log`.

To inspect it on Windows:

```powershell
Get-Content "$HOME\.codex-watchdog\watchdog.log" -Tail 30
```

If troubleshooting, review the log before sharing it. Keep your computer awake until the resumed task finishes. A scheduled shutdown can interrupt an active turn.

## Resume preflight (v0.1.2)

When a conversation fails due to quota, fully quit Codex Desktop and any other Codex client holding that conversation. Codex uses exclusive thread ownership, so leaving an idle desktop app open can cause `thread/resume` to fail with JSON-RPC code `-32600`. Never delete lock files or force a takeover. To test access immediately, without starting a turn or waiting for the quota reset:

```powershell
python codex_watchdog.py --check-resume
```

This opens and closes a local app-server session using the same resume request as active mode, without sending a continuation. Active mode also performs this check automatically for quota-failed turns. Error categories distinguish recognized ownership conflicts, provider mismatches, server shutdown and unknown rejections without logging raw messages or personal identifiers. Six new offline tests and Python compilation passed; live Windows resumption remains unverified. Keep the desktop app closed throughout monitoring.
