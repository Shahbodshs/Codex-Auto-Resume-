#!/usr/bin/env python3
"""Local Codex quota watchdog. Python 3.9+, standard library only.
No network client, credential files, password prompts, or persistent logs.
Only the official Codex executable communicates with OpenAI.
"""
import argparse
import datetime as dt
import json
import os
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import threading
import time

POLL = 60
PROMPT = ("Continue the original unfinished task from where the usage limit interrupted "
          "you. Review existing changes first; do not redo completed work. "
          "Stay within the original task and project. Do not access credentials, email, or unrelated "
          "connected apps. Stop when finished or if human input is needed.")

class Stop(Exception):
    pass


def say(message):
    print(f"[{dt.datetime.now():%H:%M:%S}] {message}", flush=True)


def executable(override):
    if override:
        p = Path(override).expanduser().resolve()
        if p.is_file():
            return str(p)
        raise Stop("The specified Codex executable does not exist.")
    if os.name == 'nt':
        native = Path(os.environ.get('LOCALAPPDATA', '')) / 'Programs/OpenAI/Codex/bin/codex.exe'
        if native.is_file():
            return str(native)
    found = shutil.which('codex') or shutil.which('codex.exe') or shutil.which('codex.cmd')
    if not found:
        raise Stop("Codex CLI not found. Install the official CLI and reopen PowerShell.")
    return found


def verify_login(exe):
    # Do not print the command output or read an account record.
    result = subprocess.run([exe, 'login', 'status'], capture_output=True,
                            text=True, encoding='utf-8', errors='replace', timeout=30)
    output = (result.stdout + result.stderr).lower()
    if result.returncode or 'logged in using chatgpt' not in output:
        raise Stop("Cannot confirm ChatGPT subscription login. Run 'codex login status' "
                   "and, if needed, 'codex login' in PowerShell. No API-key fallback.")


class Server:
    def __init__(self, exe):
        self.exe = exe
        self.messages = queue.Queue()
        self.sequence = 0
        self.pending = []
        self.proc = None

    def __enter__(self):
        self.proc = subprocess.Popen([self.exe, 'app-server'], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     text=True, encoding='utf-8', errors='replace', bufsize=1)
        threading.Thread(target=self.reader, daemon=True).start()
        try:
            self.call('initialize', {'clientInfo': {'name': 'local_quota_watchdog',
                      'title': 'Local Codex Watchdog', 'version': '1.0.0'}})
            self.send({'method': 'initialized', 'params': {}})
            return self
        except BaseException:
            self.__exit__(None, None, None)
            raise

    def reader(self):
        try:
            for line in self.proc.stdout:
                try:
                    msg = json.loads(line)
                    if isinstance(msg, dict):
                        self.messages.put(msg)
                except ValueError:
                    continue
        finally:
            self.messages.put(None)

    def send(self, data):
        self.proc.stdin.write(json.dumps(data, ensure_ascii=True) + '\n')
        self.proc.stdin.flush()

    def receive(self, timeout=120):
        try:
            msg = self.messages.get(timeout=timeout)
        except queue.Empty:
            raise Stop('Codex did not respond. Stopping rather than submitting a duplicate turn.')
        if msg is None:
            raise Stop('Codex connection closed. Check Codex before restarting the watchdog.')
        if 'id' in msg and 'method' in msg:
            # Never grant a tool permission or provide credentials/input automatically.
            self.send({'id': msg['id'], 'error': {'code': -32603,
                       'message': 'Watchdog does not grant approvals or provide user input.'}})
            raise Stop('Codex requested human input or approval. Nothing was approved; check Codex.')
        return msg

    def call(self, method, params=None, timeout=120):
        self.sequence += 1
        ident = self.sequence
        self.send({'id': ident, 'method': method, 'params': params or {}})
        deadline = time.monotonic() + timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise Stop(f'Codex timed out during {method}. No automatic retry of this request.')
            msg = self.receive(left)
            if msg.get('id') == ident:
                if 'error' in msg:
                    code = msg['error'].get('code', 'unknown')
                    raise Stop(f'Codex rejected {method} (code {code}). Check your CLI version/login.')
                return msg.get('result', {})
            # Only retain completion/error events that can arrive before the turn/start reply.
            if msg.get('method') in ('turn/completed', 'error'):
                self.pending.append(msg)

    def __exit__(self, *exc):
        if self.proc is None:
            return
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        self.proc.stdout.close()


def choose(exe, supplied):
    with Server(exe) as s:
        if supplied:
            t = s.call('thread/read', {'threadId': supplied}).get('thread', {})
        else:
            rows = s.call('thread/list', {'limit': 30, 'archived': False,
                                          'currentAccountOnly': True,
                                          'sourceKinds': ['cli', 'vscode', 'exec', 'appServer']}).get('data', [])
            if not rows:
                raise Stop('No local Codex sessions found. Check that CLI and desktop use the same local history.')
            print('\nRecent local Codex sessions (displayed only on this computer):')
            for i, t in enumerate(rows, 1):
                label = str(t.get('name') or t.get('preview') or 'Untitled')
                label = ''.join(c if c.isprintable() else ' ' for c in label)[:85]
                print(f'{i:2}. {label}  [{t.get("id", "?")}]')
            try:
                index = int(input('\nChoose session number: '))
                if not 1 <= index <= len(rows):
                    raise ValueError
            except ValueError:
                raise Stop('Invalid session number.')
            t = rows[index - 1]
        if t.get('modelProvider') != 'openai':
            raise Stop('Only first-party OpenAI Codex threads are supported.')
        if not t.get('id') or not t.get('cwd') or not Path(t['cwd']).is_dir():
            raise Stop('This thread has no accessible local project directory.')
        return t['id'], str(Path(t['cwd']).resolve())


def latest(s, thread_id):
    data = s.call('thread/turns/list', {'threadId': thread_id, 'limit': 1,
                                       'sortDirection': 'desc', 'itemsView': 'notLoaded'}).get('data', [])
    return data[0] if data else None


def quota_failure(turn):
    if not turn or turn.get('status') != 'failed':
        return False
    error = turn.get('error') or {}
    info = error.get('codexErrorInfo')
    if info == 'usageLimitExceeded' or (isinstance(info, dict) and 'usageLimitExceeded' in info):
        return True
    # Some earlier versions omit the typed reason. Only match specific quota language.
    if info not in (None, 'rateLimitExceeded'):
        return False
    message = str(error.get('message', '')).lower()
    return any(x in message for x in ('usage limit', 'usage quota', 'weekly limit', '5-hour limit', 'five-hour limit'))


def quota_state(result, now=None):
    """Return (ready, seconds_to_wait, display). Fail closed on unknown quotas."""
    now = time.time() if now is None else now
    by_id = result.get('rateLimitsByLimitId') or {}
    bucket = by_id.get('codex') or result.get('rateLimits')
    if not isinstance(bucket, dict) or bucket.get('limitId') not in (None, 'codex'):
        raise Stop('Codex subscription quota could not be verified.')
    windows = [bucket.get(k) for k in ('primary', 'secondary') if bucket.get(k) is not None]
    if not windows:
        raise Stop('No rolling quota windows returned. Stopping safely.')
    blocked, labels = [], []
    for w in windows:
        used = w.get('usedPercent')
        if not isinstance(used, (int, float)) or not 0 <= used <= 100:
            raise Stop('Unexpected quota percentage; refusing to resume.')
        duration = w.get('windowDurationMins')
        labels.append(f'{duration or "?"} min: {used:g}% used')
        if used >= 100:
            reset = w.get('resetsAt')
            if not isinstance(reset, (int, float)):
                raise Stop('Quota exhausted but reset timestamp missing.')
            blocked.append(reset)
    desc = ', '.join(labels)
    if blocked:
        when = max(blocked)
        desc += ' | next eligible reset: ' + dt.datetime.fromtimestamp(when).astimezone().strftime('%Y-%m-%d %H:%M:%S %Z')
        return False, max(30, min(900, when - now + 5)), desc
    if bucket.get('rateLimitReachedType') or bucket.get('spendControlReached'):
        return False, POLL, desc + ' | server still reports a limit'
    return True, 0, desc


def resume(s, thread_id, cwd):
    # Explicit, user-consented workspace sandbox; no full-access mode.
    r = s.call('thread/resume', {'threadId': thread_id, 'excludeTurns': True,
                                'cwd': cwd, 'sandbox': 'workspace-write',
                                'approvalPolicy': 'on-request'})
    if r.get('thread', {}).get('id') != thread_id:
        raise Stop('Unexpected resumed thread ID.')
    s.pending.clear()
    response = s.call('turn/start', {'threadId': thread_id,
        'input': [{'type': 'text', 'text': PROMPT}], 'cwd': cwd,
        'approvalPolicy': 'on-request', 'sandboxPolicy': {
            'type': 'workspaceWrite', 'writableRoots': [cwd], 'networkAccess': False}})
    turn_id = response.get('turn', {}).get('id')
    if not turn_id:
        raise Stop('No turn ID returned. Check Codex; do not retry blindly.')
    say('Codex is working in the original conversation. Ctrl+C stops the watchdog.')
    last_heartbeat = time.monotonic()
    while True:
        if s.pending:
            msg = s.pending.pop(0)
        else:
            # Long turns can legitimately produce no events for a while.
            try:
                msg = s.receive(600)
            except Stop:
                raise
        p = msg.get('params') or {}
        if msg.get('method') == 'turn/completed' and p.get('threadId') == thread_id:
            turn = p.get('turn') or {}
            if turn.get('id') == turn_id:
                return turn
        if time.monotonic() - last_heartbeat >= 60:
            say('Codex turn still in progress...')
            last_heartbeat = time.monotonic()


def watch(exe, thread_id, cwd, dry_run):
    last_seen = None
    last_attempt = None
    unblocked_attempts = 0
    while True:
        with Server(exe) as s:
            turn = latest(s, thread_id)
            if not turn:
                raise Stop('No existing turn to monitor. Send your task in Codex first.')
            status, tid = turn.get('status'), turn.get('id')
            if not tid:
                raise Stop('Missing turn ID.')
            if (tid, status) != last_seen:
                say(f'Latest turn status: {status}')
                last_seen = tid, status
            if status == 'completed':
                say('Turn completed normally. No continuation sent.'); return
            if status == 'inProgress':
                delay = POLL
            elif not quota_failure(turn):
                raise Stop('Latest turn is not a recognized usage-limit failure. No continuation sent.')
            else:
                if tid == last_attempt:
                    raise Stop('The same failed turn was already submitted for resume. Stopping to prevent duplicates.')
                ready, delay, desc = quota_state(s.call('account/rateLimits/read'))
                say(desc)
                if not ready:
                    unblocked_attempts = 0
                if ready:
                    if unblocked_attempts >= 2:
                        raise Stop('Repeated quota failures despite reported available quota. Check Codex.')
                    # Confirm the turn has not changed during the quota read.
                    current = latest(s, thread_id)
                    if not current or current.get('id') != tid or not quota_failure(current):
                        raise Stop('The selected session changed. No continuation sent.')
                    if dry_run:
                        say('DRY RUN: would resume this exact conversation now. Nothing sent.'); return
                    last_attempt = tid
                    unblocked_attempts += 1
                    final = resume(s, thread_id, cwd)
                    if final.get('status') == 'completed':
                        say('Codex completed its turn. Watchdog finished.'); return
                    if not quota_failure(final):
                        raise Stop('Codex stopped for a non-quota reason. Check the original conversation.')
                    say('Usage limit reached again; waiting for the next eligible reset.')
                    delay = POLL
        time.sleep(delay)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--codex', help='Path to your trusted official Codex CLI executable')
    p.add_argument('--thread', help='Exact local thread ID (otherwise choose from a list)')
    p.add_argument('--dry-run', action='store_true', help='Monitor but never submit a message')
    args = p.parse_args()
    try:
        exe = executable(args.codex)
        print('Codex executable:', exe)
        verify_login(exe)
        tid, cwd = choose(exe, args.thread)
        print('\nSelected thread:', tid, '\nProject:', cwd)
        print('Do not interact with this thread in another Codex window while monitoring.\n'
              'Only quota failures are resumed. No credentials or approvals are requested.\n'
              'Resumed turns use workspace-write, restricted network and on-request approvals.\n'
              'Codex may edit project files. Use version control/backups.')
        if not args.dry_run and input('Type YES to authorize unattended project edits: ') != 'YES':
            raise Stop('Cancelled.')
        watch(exe, tid, cwd, args.dry_run)
        return 0
    except KeyboardInterrupt:
        say('Stopped by you. Check Codex before restarting.'); return 130
    except (Stop, OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError) as e:
        # Do not print raw protocol responses or account data.
        say(str(e) if isinstance(e, Stop) else f'Stopped safely: {type(e).__name__}. Check Codex and your setup.')
        return 1

if __name__ == '__main__':
    sys.exit(main())
