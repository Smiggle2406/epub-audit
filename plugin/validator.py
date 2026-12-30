__license__ = 'GPL v3'
__copyright__ = '2026, Smiggle2406'

# Runs epubcheck, the W3C's EPUB validator. It's a separate Java program, so it's downloaded once and kept with
# calibre's plugins.

import collections
import glob
import hashlib
import itertools
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile

VERSION = '5.4.0'
URL = f'https://github.com/w3c/epubcheck/releases/download/v{VERSION}/epubcheck-{VERSION}.zip'
SHA256 = '33350c61038e71dfb3d45a76aed04bf5481e6d5500cb780f6e98db8bbd15a28c'
SIZE = 33093170
TIME_LIMIT = 300

Message = collections.namedtuple('Message', 'level text times where')  # the levels are fatal, error and warning


class ValidatorError(Exception):

    def __init__(self, msg, details=''):
        Exception.__init__(self, msg)
        self.details = details


class Stopped(Exception):
    pass


class Result:

    def __init__(self, messages):
        self.messages = messages
        fatal, errors, self.warnings = (sum(m.times for m in messages if m.level == x) for x in ('fatal', 'error', 'warning'))
        self.fatal, self.errors = fatal, fatal + errors

    @property
    def short(self):
        if not (self.errors or self.warnings):
            return 'No errors'
        parts = [f'{n:,} {what}{"" if n == 1 else "s"}' for n, what in ((self.errors, 'error'), (self.warnings, 'warning')) if n]
        return ', '.join(parts)


# Finding Java {{{
def _mac_java():
    # Asking /usr/bin/java when there is none makes macOS offer to install it, so ask this instead
    try:
        home = subprocess.run(['/usr/libexec/java_home'], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, timeout=20)
        if home.returncode == 0:
            yield os.path.join(home.stdout.decode('utf-8', 'replace').strip(), 'bin', 'java')
    except (OSError, subprocess.SubprocessError):
        pass
    for folder in ('/opt/homebrew/opt', '/usr/local/opt'):
        yield from sorted(glob.glob(folder + '/openjdk*/bin/java'))
    yield os.path.expanduser('~/.sdkman/candidates/java/current/bin/java')
    # PyCharm, IntelliJ and Android Studio come with a copy of Java
    for folder in ('/Applications', os.path.expanduser('~/Applications')):
        yield from sorted(glob.glob(folder + '/*.app/Contents/jbr/Contents/Home/bin/java'))


def _windows_java():
    yield shutil.which('java')
    for folder in {os.environ.get(x) for x in ('ProgramFiles', 'ProgramW6432', 'LOCALAPPDATA')} - {None}:
        for maker in ('Java', 'Eclipse Adoptium', 'Microsoft', 'Zulu', 'Amazon Corretto', 'BellSoft', os.path.join('Programs', 'Eclipse Adoptium')):
            yield from sorted(glob.glob(os.path.join(folder, maker, '*', 'bin', 'java.exe')), reverse=True)
        yield from sorted(glob.glob(os.path.join(folder, 'JetBrains', '*', 'jbr', 'bin', 'java.exe')))


def find_java(platform=sys.platform):
    ' The path of a Java program on this computer, or None '
    home = os.environ.get('JAVA_HOME')
    first = [os.path.join(home, 'bin', 'java.exe' if platform == 'win32' else 'java')] if home else []
    others = _mac_java() if platform == 'darwin' else _windows_java() if platform == 'win32' else [shutil.which('java')]
    return next((p for p in itertools.chain(first, others) if p and os.path.isfile(p) and os.access(p, os.X_OK)), None)


def java_owner(java):
    ' The app that this Java came inside, if any '
    m = re.search(r'/([^/]+)\.app/', java or '')
    return m.group(1) if m else ''
# }}}


# Getting epubcheck {{{
def jar_in(folder):
    path = os.path.join(folder, f'epubcheck-{VERSION}', 'epubcheck.jar')
    return path if os.path.isfile(path) else None


def download(folder, open_url, progress=lambda done, total: None, stopped=lambda: False):
    ' Get epubcheck from the W3C and unpack it. Nothing is kept unless it is exactly the file it should be '
    os.makedirs(folder, exist_ok=True)
    fd, temp = tempfile.mkstemp(suffix='.zip', dir=folder)
    try:
        seen, done = hashlib.sha256(), 0
        with os.fdopen(fd, 'wb') as f:
            try:
                source = open_url(URL)
                while True:
                    if stopped():
                        raise Stopped()
                    block = source.read(1 << 16)
                    if not block:
                        break
                    f.write(block)
                    seen.update(block)
                    done += len(block)
                    if done > SIZE:
                        break
                    progress(done, SIZE)
            except Stopped:
                raise
            except Exception as e:
                raise ValidatorError("Couldn't download epubcheck. Check your internet connection and try again.", str(e)) from e
        if done != SIZE or seen.hexdigest() != SHA256:
            raise ValidatorError("The download wasn't the epubcheck file it should be, so it was thrown away.", f'{done} bytes, SHA-256 {seen.hexdigest()}')
        target = os.path.join(folder, f'epubcheck-{VERSION}')
        shutil.rmtree(target, ignore_errors=True)
        with zipfile.ZipFile(temp) as z:
            z.extractall(folder)
    finally:
        if os.path.exists(temp):
            os.remove(temp)
    if not jar_in(folder):
        raise ValidatorError("epubcheck couldn't be unpacked.")
# }}}


def run(java, jar, book, stopped=lambda: False, time_limit=TIME_LIMIT):
    ' Check one book. The report goes through a file, because the letters in Java\'s own output depend on the computer '
    with tempfile.TemporaryDirectory(prefix='epub-audit-') as folder:
        copy, report, log = (os.path.join(folder, n) for n in ('book.epub', 'report.json', 'log.txt'))
        shutil.copyfile(book, copy)
        env = {k: v for k, v in os.environ.items() if k not in ('LD_LIBRARY_PATH', 'DYLD_LIBRARY_PATH', 'DYLD_FRAMEWORK_PATH', 'CLASSPATH')}
        extra = {'creationflags': subprocess.CREATE_NO_WINDOW} if sys.platform == 'win32' else {}
        # Without "headless", Java puts an icon in the Dock on a Mac
        cmd = [java, '-Djava.awt.headless=true', '-Xss1024k', '-jar', jar, 'book.epub', '--json', 'report.json', '--locale', 'en', '--quiet']
        with open(log, 'wb') as out:
            try:
                p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=out, stderr=out, cwd=folder, env=env, **extra)
            except OSError as e:
                raise ValidatorError("Java wouldn't start.", f'{java}\n{e}') from e
            give_up = time.monotonic() + time_limit
            while p.poll() is None:
                late = time.monotonic() > give_up
                if stopped() or late:
                    p.kill()
                    p.wait()
                    if late:
                        raise ValidatorError(f'epubcheck was still going after {time_limit // 60} minutes, so it was stopped.')
                    raise Stopped()
                time.sleep(0.05)
        try:
            with open(report, encoding='utf-8') as f:
                return read_report(json.load(f))
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            with open(log, 'rb') as f:
                said = f.read().decode('utf-8', 'replace').strip()
            if 'UnsupportedClassVersionError' in said:
                raise ValidatorError('Your Java is too old for epubcheck, which needs Java 8 or newer.', said[-2000:]) from e
            raise ValidatorError("epubcheck didn't finish.", f'{java}\nexit code {p.returncode}\n{said[-2000:]}') from e


def read_report(d):
    ' epubcheck\'s report, with messages that only differ in small ways counted together '
    kinds = {}
    for m in d['messages']:
        if m['severity'] not in ('FATAL', 'ERROR', 'WARNING'):
            continue
        level = m['severity'].lower()
        text = re.sub(r'\s+', ' ', re.sub(r'^(?:Fatal )?Error while parsing file: ', '', m['message'])).strip()
        places = [(x.get('path') or '', x.get('line') or 0) for x in m.get('locations') or ()]
        times = max(1, len(places) + (m.get('additionalLocations') or 0))
        if len(text) > 110:  # it can go on to list dozens of things that would have been allowed
            text = text.split('; expected')[0][:160]
        key = level, m['ID'], re.sub(r'"[^"]*"|\d+', '', text)
        if key in kinds:
            kinds[key][1] += times
        else:
            name, line = places[0] if places else ('', 0)
            kinds[key] = [text, times, os.path.basename(name) + (f', line {line}' if line > 0 else '') if name else '']
    messages = [Message(level, text, times, where) for (level, _, _), (text, times, where) in kinds.items()]
    messages.sort(key=lambda m: (('fatal', 'error', 'warning').index(m.level), -m.times))
    return Result(messages)
