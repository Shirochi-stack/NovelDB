"""Shared UTF-8 text export for combined and per-request output."""

import os
import re
import shutil
import time


def _open_for_writing(path):
    """Open `path` for writing, or None when another program keeps it locked.

    A brief lock (a sync client or virus scanner reading the file) is waited out. Writing
    over the file in place, rather than deleting it first, also works while a reader that
    allows writes has it open.
    """
    for attempt in range(6):
        try:
            return open(path, 'w', encoding='utf-8')
        except PermissionError:
            if attempt < 5:
                time.sleep(0.25)
    return None


def _write_beside_if_locked(path, write, log):
    """Write a file; when it is open elsewhere, write it next to it as "<name> (new).txt".

    Returns the path written. Raises only when no name could be written at all.
    """
    stem, extension = os.path.splitext(path)
    candidates = [path] + [f'{stem} (new{"" if n == 1 else f" {n}"}){extension}' for n in range(1, 6)]
    for candidate in candidates:
        stream = _open_for_writing(candidate)
        if stream is None:
            continue
        with stream:
            write(stream)
        if candidate != path and log:
            log(f"  ⚠ {os.path.basename(path)} is open in another program, so this copy was "
                f"saved as {os.path.basename(candidate)}.")
        return candidate
    raise PermissionError(f"{path} is open in another program (close it there and generate again)")


def write_text_output(anchor_path, entries, separate=False, log=None):
    """Write (position, title, text) entries and return the output location.

    Separate output uses the anchor stem as a book directory, with one
    numbered TXT file per successful request directly inside it. A file
    another program keeps open never fails the output: the new text is saved
    beside it as "<name> (new).txt" and `log` says so.
    """
    if not separate:
        def write_all(stream):
            for _position, _title, content in entries:
                stream.write(content)
        return _write_beside_if_locked(anchor_path, write_all, log)

    output_dir = os.path.abspath(os.path.splitext(anchor_path)[0])
    parent_dir = os.path.dirname(os.path.abspath(anchor_path))
    # Only clear the book folder directly beneath the selected output parent.
    # Reject links so cleanup cannot follow a redirected folder elsewhere.
    if (output_dir == parent_dir
            or os.path.commonpath([parent_dir, output_dir]) != parent_dir):
        raise ValueError('Separate TXT output must use a book folder')
    if (os.path.islink(output_dir)
            or getattr(os.path, 'isjunction', lambda path: False)(output_dir)):
        raise ValueError('Separate TXT output folder cannot be a link')
    # The folder itself is kept (Windows refuses to delete one File Explorer or a sync client has
    # open), the chapter files are written over in place, and only then is what the earlier run
    # left and this one did not write removed.
    os.makedirs(output_dir, exist_ok=True)
    written = set()
    for position, title, content in entries:
        safe_title = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', str(title or 'Chapter'))
        safe_title = safe_title.strip('. ')[:80].rstrip('. ') or 'Chapter'
        # Numbered headings already identify the chapter; do not prepend a
        # second sequence that counts notices and the selected range.
        numbered_title = re.match(r'^(?:\d+[.)]\s|Chapter \d+$)', safe_title)
        name = safe_title if numbered_title else f'{position:04d} {safe_title}'
        target = os.path.join(output_dir, name + '.txt')
        saved = _write_beside_if_locked(target, lambda stream, text=content: stream.write(text), log)
        written.add(os.path.normcase(saved))
        if saved != target:
            written.add(os.path.normcase(target))  # the open file stays where it is
    for entry in list(os.scandir(output_dir)):
        if os.path.normcase(entry.path) in written:
            continue
        if entry.is_dir(follow_symlinks=False):
            shutil.rmtree(entry.path, ignore_errors=True)
            continue
        try:
            os.remove(entry.path)
        except OSError:
            if log:
                log(f"  ⚠ {entry.name} from an earlier run is open in another program and was left in the folder.")
    return output_dir
