"""Shared UTF-8 text export for combined and per-request output."""

import os
import re
import shutil
import time


def _retry(action, path):
    """Run a file action, waiting out a brief lock (a sync client or virus scanner reading it)."""
    for attempt in range(10):
        try:
            return action()
        except PermissionError:
            if attempt == 9:
                raise PermissionError(
                    f"{path} is open in another program (close it there and generate again)") from None
            time.sleep(0.3)


def write_text_output(anchor_path, entries, separate=False):
    """Write (position, title, text) entries and return the output location.

    Separate output uses the anchor stem as a book directory, with one
    numbered TXT file per successful request directly inside it.
    """
    if not separate:
        with _retry(lambda: open(anchor_path, 'w', encoding='utf-8'), anchor_path) as stream:
            for _position, _title, content in entries:
                stream.write(content)
        return anchor_path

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
    # The chapter files of an earlier run are removed, but not the folder itself: Windows refuses
    # to delete a folder File Explorer (or a sync client) has open, which failed the whole output.
    if os.path.isdir(output_dir):
        for entry in list(os.scandir(output_dir)):
            if entry.is_dir(follow_symlinks=False):
                shutil.rmtree(entry.path, ignore_errors=True)
            else:
                _retry(lambda entry=entry: os.remove(entry.path), entry.path)
    os.makedirs(output_dir, exist_ok=True)
    for position, title, content in entries:
        safe_title = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', str(title or 'Chapter'))
        safe_title = safe_title.strip('. ')[:80].rstrip('. ') or 'Chapter'
        # Numbered headings already identify the chapter; do not prepend a
        # second sequence that counts notices and the selected range.
        numbered_title = re.match(r'^(?:\d+[.)]\s|Chapter \d+$)', safe_title)
        name = safe_title if numbered_title else f'{position:04d} {safe_title}'
        target = os.path.join(output_dir, name + '.txt')
        with _retry(lambda: open(target, 'w', encoding='utf-8'), target) as stream:
            stream.write(content)
    return output_dir
