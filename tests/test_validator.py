# Finding Java, getting epubcheck and reading its report. Nothing here goes online or needs Java

import hashlib
import io
import os
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import books  # noqa: F401 (finds the plugin folder)

import validator  # noqa: E402

FAKE_JAVA = '''#!{python}
import json, sys, time
folder, how = '.', {how!r}
if how == 'slow':
    time.sleep(60)
if how == 'old':
    sys.exit('Exception in thread "main" java.lang.UnsupportedClassVersionError: x')
if how == 'crash':
    sys.exit('oh no')
assert open('book.epub', 'rb').read() == b'the book' and sys.argv[1:4] == ['-Djava.awt.headless=true', '-Xss1024k', '-jar']
json.dump({{"messages": [], "checker": {{}}}}, open(sys.argv[sys.argv.index('--json') + 1], 'w'))
print('caf\u00e9')
sys.exit(1)
'''


class Validator(unittest.TestCase):

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def program(self, path):
        path = self.folder / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('')
        path.chmod(0o755)
        return str(path)

    # Finding Java {{{
    def mac(self, home=None, apps=()):
        ' find_java as it works on a Mac, where java_home gives this answer and these programs match the search for apps '
        def run(cmd, **kw):
            self.assertEqual(cmd, ['/usr/libexec/java_home'])
            return subprocess.CompletedProcess(cmd, 0 if home else 1, (home or '').encode() + b'\n')
        with mock.patch.dict(os.environ, clear=True), mock.patch.object(validator.subprocess, 'run', run), \
                mock.patch.object(validator.glob, 'glob', lambda p: list(apps) if p.startswith('/Applications/') else []), \
                mock.patch.object(validator.shutil, 'which', lambda x: '/usr/bin/java'):
            return validator.find_java('darwin')

    def test_java_on_a_mac(self):
        installed, pycharm = self.program('jdk/bin/java'), self.program('PyCharm.app/Contents/jbr/Contents/Home/bin/java')
        self.assertEqual(self.mac(home=str(self.folder / 'jdk'), apps=[pycharm]), installed)
        self.assertEqual(self.mac(apps=[pycharm]), pycharm)
        # /usr/bin/java is always there on a Mac, and only offers to install Java
        self.assertIsNone(self.mac())
        self.assertEqual((validator.java_owner(pycharm), validator.java_owner(installed), validator.java_owner(None)), ('PyCharm', '', ''))

    def test_java_elsewhere(self):
        java = self.program('jdk/bin/java')
        with mock.patch.dict(os.environ, {'JAVA_HOME': str(self.folder / 'jdk')}):
            self.assertEqual(validator.find_java('linux'), java)
        with mock.patch.dict(os.environ, {'JAVA_HOME': '/nowhere', 'PATH': str(self.folder / 'jdk/bin')}):
            self.assertEqual(validator.find_java('linux'), java)
        with mock.patch.dict(os.environ, {'PATH': ''}, clear=True):
            self.assertIsNone(validator.find_java('linux'))
    # }}}

    # Getting epubcheck {{{
    def download(self, data, **kw):
        good = io.BytesIO()
        with zipfile.ZipFile(good, 'w') as z:
            z.writestr(f'epubcheck-{validator.VERSION}/epubcheck.jar', 'jar' * 40000)
        good = good.getvalue()
        with mock.patch.object(validator, 'SIZE', len(good)), mock.patch.object(validator, 'SHA256', hashlib.sha256(good).hexdigest()):
            return validator.download(str(self.folder), lambda url: io.BytesIO(data(good)), **kw)

    def test_download(self):
        self.assertIsNone(validator.jar_in(str(self.folder)))
        steps = []
        self.download(lambda x: x, progress=lambda done, total: steps.append(done / total))
        self.assertEqual((steps[-1], os.listdir(self.folder)), (1.0, [f'epubcheck-{validator.VERSION}']))
        self.assertTrue(validator.jar_in(str(self.folder)))

    def test_wrong_downloads_are_thrown_away(self):
        for name, data in (('changed', lambda x: x[:-1] + b'!'), ('cut short', lambda x: x[:-9]), ('too long', lambda x: x + b'more'), ('a web page', lambda x: b'<html>')):
            with self.subTest(name=name):
                self.assertRaisesRegex(validator.ValidatorError, 'thrown away', self.download, data)
                self.assertEqual(os.listdir(self.folder), [])

        def offline(good):
            raise OSError('no route')
        self.assertRaisesRegex(validator.ValidatorError, "Couldn't download", self.download, offline)
        self.assertRaises(validator.Stopped, self.download, lambda x: x, stopped=lambda: True)
        self.assertEqual(os.listdir(self.folder), [])

    def test_the_real_address(self):
        self.assertTrue(validator.URL.startswith('https://github.com/w3c/epubcheck/releases/download/v'))
        self.assertRegex(validator.SHA256, '^[0-9a-f]{64}$')
    # }}}

    # Running it {{{
    @unittest.skipIf(sys.platform == 'win32', 'uses a script as a stand-in for Java')
    def run_with(self, how, **kw):
        java, book = self.folder / 'java', self.folder / 'b\u00f6ok.epub'
        java.write_text(FAKE_JAVA.format(python=sys.executable, how=how), encoding='utf-8')
        java.chmod(0o755)
        book.write_bytes(b'the book')
        return validator.run(str(java), 'epubcheck.jar', str(book), **kw)

    def test_run(self):
        self.assertEqual(self.run_with('fine').short, 'No errors')
        self.assertRaisesRegex(validator.ValidatorError, 'too old', self.run_with, 'old')
        with self.assertRaisesRegex(validator.ValidatorError, "didn't finish") as e:
            self.run_with('crash')
        self.assertIn('oh no', e.exception.details)
        self.assertRaisesRegex(validator.ValidatorError, "wouldn't start", validator.run, '/nowhere/java', 'x', str(self.folder / 'b\u00f6ok.epub'))

    def test_it_can_be_stopped(self):
        start = time.monotonic()
        self.assertRaises(validator.Stopped, self.run_with, 'slow', stopped=lambda: time.monotonic() > start + 0.5)
        self.assertRaisesRegex(validator.ValidatorError, 'still going', self.run_with, 'slow', time_limit=0.5)
        self.assertLess(time.monotonic() - start, 20)
    # }}}

    def test_report(self):
        def message(severity, ident, text, *places, more=0):
            return {'severity': severity, 'ID': ident, 'message': text, 'additionalLocations': more, 'locations': [{'path': p, 'line': n} for p, n in places]}
        r = validator.read_report({'messages': [
            message('ERROR', 'RSC-005', 'Error while parsing file: attribute "alt" not allowed here; expected attribute ' + '"class", ' * 30, ('OEBPS/a.xhtml', 8)),
            message('ERROR', 'RSC-005', 'Error while parsing file: attribute "value" not allowed here; expected attribute ' + '"lang", ' * 30, ('OEBPS/b.xhtml', 5), ('OEBPS/c.xhtml', 6), more=84),
            message('WARNING', 'OPF-085', '"dc:identifier" value "1" is marked as a UUID', ('OEBPS/x.opf', -1)),
            message('USAGE', 'OPF-088', 'never mind', ('OEBPS/x.opf', 1)),
            message('FATAL', 'RSC-016', 'Fatal Error while parsing file: The entity "copy" was referenced', ('OEBPS/d.xhtml', 3)),
        ]})
        self.assertEqual((r.short, r.fatal, r.errors, r.warnings), ('88 errors, 1 warning', 1, 88, 1))
        self.assertEqual([tuple(m) for m in r.messages], [
            ('fatal', 'The entity "copy" was referenced', 1, 'd.xhtml, line 3'),
            ('error', 'attribute "alt" not allowed here', 87, 'a.xhtml, line 8'),
            ('warning', '"dc:identifier" value "1" is marked as a UUID', 1, 'x.opf')])
        self.assertEqual(validator.read_report({'messages': []}).short, 'No errors')


if __name__ == '__main__':
    unittest.main()
