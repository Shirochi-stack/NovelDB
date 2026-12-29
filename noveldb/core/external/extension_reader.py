"""Read BKR chapters in a hidden Chromium window without a debugging connection.

The page communicates with a local, per-download extension. Image recognition
stays in the app process; chapter text is accepted only after the page supplies
readable prose. The extension cannot access other browser tabs or services.
"""

from __future__ import annotations

import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import unquote, urlsplit

from noveldb.core import browser_install


def _same_page(first: str, second: str) -> bool:
    a, b = urlsplit(first), urlsplit(second)
    return (a.scheme, a.netloc, unquote(a.path).rstrip('/')) == (
        b.scheme, b.netloc, unquote(b.path).rstrip('/'))


def _extension_files() -> Path:
    base = Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parents[3]))
    return base / 'noveldb' / 'core' / 'external' / 'bkr_extension'


class ExtensionReaderWindow:
    """One private profile, one browser process and a sequential episode queue."""

    def __init__(self, scraper, *, fresh=False):
        self.scraper = scraper
        self.fresh = fresh
        self.profile = tempfile.TemporaryDirectory(prefix='nd-bkr-reader-', ignore_cleanup_errors=True)
        self.root = Path(self.profile.name)
        self.profile_path = self.root / 'profile'
        self.process = None
        self.server = None
        self.thread = None
        self.lock = threading.RLock()
        self.task = None
        self.last_error = ''
        self.secret = secrets.token_hex(20)
        try:
            self.binary = self._browser_binary()
            self._seed_profile()
            self._start_server()
            self._write_extension()
        except Exception:
            self.close()
            raise

    def _browser_binary(self) -> str:
        binary = Path(self.scraper._playwright.chromium.executable_path)
        if not binary.is_file():
            self.scraper.log('[BKR] Preparing the hidden reader browser.')
            browser_install.install_chromium(self.scraper.log)
            binary = Path(self.scraper._playwright.chromium.executable_path)
        if not binary.is_file():
            raise RuntimeError('The hidden reader browser is unavailable.')
        return str(binary)

    def _seed_profile(self):
        if self.fresh:
            return
        source = self.scraper._context
        if not source:
            return
        cookies = [cookie for cookie in source.cookies()
                   if self.scraper._is_bkr('https://' + cookie.get('domain', '').lstrip('.'))]
        if not cookies:
            return
        context = self.scraper._playwright.chromium.launch_persistent_context(
            str(self.profile_path), executable_path=self.binary, headless=True)
        try:
            context.add_cookies(cookies)
        finally:
            context.close()

    def _start_server(self):
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                if self.path != '/rpc/' + owner.secret:
                    self.send_error(404)
                    return
                size = int(self.headers.get('Content-Length') or 0)
                if not 0 < size <= 4_000_000:
                    self.send_error(413)
                    return
                try:
                    message = json.loads(self.rfile.read(size))
                    result = owner._request(message) if isinstance(message, dict) else {}
                except Exception:
                    result = {}
                payload = json.dumps(result, ensure_ascii=True).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, _format, *_args):
                pass

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def _write_extension(self):
        source = _extension_files()
        directory = self.root / 'extension'
        directory.mkdir()
        for name in ('manifest.json', 'content.js'):
            shutil.copyfile(source / name, directory / name)
        background = (source / 'background.js').read_text(encoding='utf-8')
        background = background.replace('__PORT__', str(self.server.server_port))
        background = background.replace('__TOKEN__', self.secret)
        (directory / 'background.js').write_text(background, encoding='utf-8')

    def _request(self, message: dict) -> dict:
        source = message.get('source', '')
        if not isinstance(source, str) or not self.scraper._is_bkr(source):
            return {}
        op = message.get('op')
        with self.lock:
            task = self.task
            if not task:
                return {}
            if op == 'hello':
                if _same_page(source, task['url']):
                    task['seen'].set()
                    return {'id': task['id'], 'done': task['event'].is_set()}
                return {}
            if op == 'next':
                return {'id': task['id'], 'url': task['url']} if message.get('id') != task['id'] else {}
            if message.get('id') != task['id'] or not _same_page(source, task['url']):
                return {}
            if op == 'result':
                parts = message.get('parts')
                if isinstance(parts, list) and len(parts) <= 500 and not task['event'].is_set():
                    task['result'] = parts
                    task['event'].set()
                return {}
            if op == 'error':
                if not task['event'].is_set():
                    task['error'] = str(message.get('reason') or 'timeout')[:50]
                    if task['error'] == 'scrambled':
                        count, finals = message.get('syllables'), message.get('finals')
                        if isinstance(count, int) and isinstance(finals, int) and 0 <= finals <= count <= 4000000:
                            detail = ('minimum 50' if count < 50 else
                                      f'{finals / count:.1%} with a final consonant, threshold 80%')
                            self.scraper.log(f'[BKR] Extracted {count} Korean syllables ({detail}).')
                    task['event'].set()
                return {}
            if op == 'status':
                value = message.get('value')
                if value == 'submitted':
                    self.scraper.log('[BKR] Submitted the matched picture in the hidden reader.')
                elif value == 'refreshed':
                    self.scraper.log('[BKR] Requested another reader picture.')
                return {}
        if op == 'solve':
            return self._solve(message)
        return {}

    @staticmethod
    def _solve(message: dict) -> dict:
        image = message.get('image', '')
        if not isinstance(image, str) or not image.startswith('data:image/') or len(image) > 3_000_000:
            return {}
        try:
            raw = base64.b64decode(image.split(',', 1)[1], validate=True)
            if message.get('kind') == 'symbols':
                from noveldb.core.external.symbol_puzzle import solve

                question = str(message.get('question') or '')[:500]
                return solve(raw, question) or {}
            if message.get('kind') == 'slider':
                from noveldb.core.external.puzzle_position import displacement

                move = displacement(raw)
                return {'move': move} if move is not None else {}
        except Exception:
            return {}
        return {}

    def _launch(self, url: str):
        args = [self.binary, '--user-data-dir=' + str(self.profile_path),
                '--disable-extensions-except=' + str(self.root / 'extension'),
                '--load-extension=' + str(self.root / 'extension'),
                '--no-first-run', '--no-default-browser-check', '--disable-background-mode',
                '--window-position=-5000,50', url]
        options = {'stdout': subprocess.DEVNULL, 'stderr': subprocess.DEVNULL}
        if sys.platform == 'win32':
            startup = subprocess.STARTUPINFO()
            startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startup.wShowWindow = 0
            options['startupinfo'] = startup
        else:
            args.insert(-1, '--start-minimized')
        self.process = subprocess.Popen(args, **options)

    def read(self, url: str) -> list | None:
        with self.lock:
            task = {'id': secrets.token_hex(8), 'url': url, 'event': threading.Event(),
                    'seen': threading.Event(), 'result': None, 'error': ''}
            self.task = task
            self.last_error = ''
            if self.process is None or self.process.poll() is not None:
                try:
                    self._launch(url)
                except Exception as exc:
                    self.last_error = f'Could not launch the hidden reader: {exc}'
                    return None
        started = time.monotonic()
        while not task['event'].wait(.2):
            if self.scraper._stop_requested:
                self.last_error = 'Download stopped.'
                return None
            if self.process.poll() is not None:
                self.last_error = 'The hidden reader browser closed unexpectedly.'
                return None
            if not task['seen'].is_set() and time.monotonic() - started > 20:
                self.last_error = 'The hidden reader did not open the episode.'
                return None
            if time.monotonic() - started > 105:
                self.last_error = 'Reader verification timed out.'
                return None
        return self._result(task)

    def _result(self, task):
        reason = task['error']
        self.last_error = {
            'limited': self.scraper._BKR_LIMIT_MESSAGE,
            'scrambled': self.scraper._BKR_SCRAMBLED_MESSAGE,
            'puzzle': self.scraper._BKR_PICTURE_MESSAGE,
            'timeout': 'Reader verification timed out.',
            'script': 'The hidden reader could not process the episode.',
        }.get(reason, reason)
        return task['result']

    def _stop_browser(self, *, cancelled=False):
        process, self.process = self.process, None
        if not process or process.poll() is not None:
            return
        if sys.platform == 'win32':
            import ctypes
            from ctypes import wintypes

            @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
            def close(hwnd, _):
                pid = wintypes.DWORD()
                ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if pid.value == process.pid:
                    ctypes.windll.user32.PostMessageW(hwnd, 0x0010, 0, 0)
                return True

            ctypes.windll.user32.EnumWindows(close, 0)
        grace = 0.5 if cancelled else 5
        try:
            process.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            process.terminate()
            try:
                process.wait(timeout=grace)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=grace)

    def reset_fresh(self):
        """Retry a scrambled session with an empty profile in the same reader slot."""
        self._stop_browser()
        self.profile_path = self.root / ('profile-fresh-' + secrets.token_hex(4))
        self.fresh = True
        self.last_error = ''

    def restart(self):
        """Restart a stalled reader without discarding its saved session."""
        self._stop_browser()
        self.last_error = ''

    def _return_cookies(self):
        destination = self.scraper._context
        if not destination or not self.profile_path.exists():
            return
        context = self.scraper._playwright.chromium.launch_persistent_context(
            str(self.profile_path), executable_path=self.binary, headless=True)
        try:
            cookies = [cookie for cookie in context.cookies()
                       if self.scraper._is_bkr('https://' + cookie.get('domain', '').lstrip('.'))]
            if cookies:
                destination.add_cookies(cookies)
        finally:
            context.close()

    def close(self, *, cancelled=False):
        try:
            self._stop_browser(cancelled=cancelled)
        except Exception as exc:
            self.scraper.log(f'[BKR] Could not close the hidden reader: {exc}')
        if self.server:
            self.server.shutdown()
            self.server.server_close()
            self.server = None
        if self.thread:
            self.thread.join(timeout=2)
            self.thread = None
        if not cancelled:
            try:
                self._return_cookies()
            except Exception as exc:
                self.scraper.log(f'[BKR] Could not save the reader session: {exc}')
        self.profile.cleanup()
