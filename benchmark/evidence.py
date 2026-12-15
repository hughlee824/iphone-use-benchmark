"""Local batch ownership and private, atomic benchmark records."""
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat
import tempfile


MAX_FILES = 256
MAX_BYTES = 64 * 1024 * 1024


@contextmanager
def live_lock():
    # Use the same inode across checkouts and output directories. Never unlink a held lock.
    path = Path.home() / '.cache' / 'iphone-use' / 'benchmark.lock'
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            raise ValueError('Invalid benchmark lock file')
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RuntimeError('Another live benchmark batch is running for this user') from error
        yield fd
    finally:
        os.close(fd)


def save(path, value):
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def archive(workspace, directory):
    """Publish a complete, bounded copy only after verifying each source file."""
    manifest = []
    remaining = MAX_BYTES
    entries = 0

    def copy_tree(parent, name, target, relative):
        nonlocal entries, remaining
        fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        try:
            target.mkdir(mode=0o700)
            with os.scandir(fd) as children:
                for child in children:
                    entries += 1
                    if entries > 2 * MAX_FILES:
                        raise ValueError('Too many evidence entries')
                    dest = target / child.name
                    key = relative / child.name
                    if child.is_dir(follow_symlinks=False):
                        copy_tree(fd, child.name, dest, key)
                        continue
                    if len(manifest) >= MAX_FILES or not child.is_file(follow_symlinks=False):
                        raise ValueError(f'Expected at most {MAX_FILES} regular evidence files')
                    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                    with os.fdopen(os.open(child.name, flags, dir_fd=fd), 'rb') as source:
                        info = os.fstat(source.fileno())
                        if not stat.S_ISREG(info.st_mode) or info.st_size > remaining:
                            raise ValueError('Invalid or oversized evidence file')
                        data = source.read(info.st_size + 1)
                        if len(data) != info.st_size:
                            raise ValueError('Evidence changed during archiving')
                    remaining -= len(data)
                    dest.write_bytes(data)
                    manifest.append(dict(path=str(key), size=len(data), sha256=hashlib.sha256(data).hexdigest()))
        finally:
            os.close(fd)

    parent = os.open(workspace, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            info = os.stat('evidence', dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            return []
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError('Expected a regular evidence directory')
        with tempfile.TemporaryDirectory(dir=directory) as staging:
            target = Path(staging) / 'evidence'
            copy_tree(parent, 'evidence', target, Path())
            target.rename(directory / 'evidence')
    finally:
        os.close(parent)
    return sorted(manifest, key=lambda item: item['path'])
