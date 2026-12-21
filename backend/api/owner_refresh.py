"""One systemd Accept=yes connection per explicitly confirmed FinTS refresh."""
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import socket
import subprocess
import time
import sys

# Socket access is restricted by the service manager. No client-supplied path,
# argument or environment value is ever used to select a bank or a command.
directory = Path(os.environ['BANK_REFRESH_DIR'])
status = directory / 'status'
command = os.environ['BANK_REFRESH_READER']


def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def save(state):
    state['updated'] = now()
    temp = status.with_suffix('.tmp')
    temp.write_text(json.dumps(state))
    temp.replace(status)


def run(peer):
    peer.settimeout(4)
    operation = peer.recv(16)
    if operation == b'batch' and os.getenv('BANK_BATCH_LIB'):
        sys.path.insert(0, os.environ['BANK_BATCH_LIB'])
        from statement_batch import viewer_batch
        peer.sendall(b'ready')
        try:
            change = json.loads(peer.makefile('rb').readline(1024))
            result = viewer_batch(change) if isinstance(change, dict) else {}
        except (OSError, ValueError, KeyError):
            result = {}
        peer.sendall(json.dumps(result).encode() + b'\n')
        return
    if operation != b'start':
        return
    with Path(os.environ['BANK_REFRESH_LOCK']).open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            peer.sendall(b'busy')
            return
        last = json.loads(status.read_text()) if status.exists() else {}
        # The clock restarts at boot. A later start time is from an earlier boot.
        if 0 <= time.monotonic() - last.get('started', -120) < 60:
            peer.sendall(b'busy')
            return
        # A stale connection cannot authorize a delayed job.
        peer.sendall(b'ready')
        if peer.recv(16) != b'confirm':
            return
        state = dict(started=time.monotonic(), active='accounts', accounts='running', miles='waiting')
        save(state)
        try:
            peer.sendall(b'accepted')
        except OSError:
            pass
        for key, args in [('accounts', []), ('miles', ['--miles'])]:
            state.update(active=key)
            state[key] = 'running'
            save(state)
            try:
                result = subprocess.run([command, '--owner-started', *args], stdin=subprocess.DEVNULL,
                                        env=dict(os.environ, BANK_OWNER_STARTED='1'),
                                        pass_fds=(lock.fileno(),))
                state[key] = 'ok' if result.returncode == 0 else 'failed'
            except OSError:
                state[key] = 'failed'
            state[key + '_at'] = now()
            save(state)
        state['active'] = None
        save(state)


if __name__ == '__main__':
    os.umask(0o027)
    with socket.socket(fileno=0) as connection:
        run(connection)
