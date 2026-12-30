# The quick fixes: they must do their job on a copy and leave everything else alone

import hashlib
import io
import tempfile
import unittest
import zipfile
from pathlib import Path

from books import book, picture, press_profile
from PIL import Image

import audit  # noqa: E402
import fixes  # noqa: E402

LEFTOVERS_2 = '''<dc:identifier opf:scheme="calibre">1234</dc:identifier>
    <dc:contributor opf:role="bkp">calibre (7.6.0) [https://calibre-ebook.com]</dc:contributor>
    <meta name="calibre:timestamp" content="2024-01-01T00:00:00+00:00"/>
    <opf:meta content='{&quot;x&quot;: 1}' name='calibre:user_metadata:#pages'/>
    <meta name="calibre:series" content="The Tides"/>
    <meta name="calibre:series_index" content="2"/>
    <meta name="cover" content="cover"/>'''
LEFTOVERS_3 = '''<dc:identifier>calibre:29</dc:identifier>
    <dc:contributor id="maker">calibre (9.21.0) [https://calibre-ebook.com]</dc:contributor>
    <meta refines="#maker" property="role" id="role">bkp</meta>
    <meta refines="#role" property="note">x</meta>
    <meta refines="#who" property="role">aut</meta>
    <meta property="calibre:timestamp">2024-01-01</meta><meta property="belongs-to-collection" id="s">The Tides</meta>'''


class Fixes(unittest.TestCase):

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.src, self.dest = Path(folder.name) / 'book.epub', Path(folder.name) / 'fixed.epub'

    def fix(self, tags=False, pictures=False, **options):
        book(self.src, **options)
        before = hashlib.sha256(self.src.read_bytes()).hexdigest()
        done = fixes.make_copy(self.src, self.dest, tags=tags, pictures=pictures)
        self.assertEqual(hashlib.sha256(self.src.read_bytes()).hexdigest(), before, 'the original must never change')
        return done

    def changed(self):
        ' The files that differ, after checking that names, order, dates and compression are the same '
        with zipfile.ZipFile(self.src) as a, zipfile.ZipFile(self.dest) as b:
            new = {i.filename: i for i in b.infolist()}
            self.assertEqual([i.filename for i in a.infolist() if i.filename in new], list(new))
            ans = {n for n in a.namelist() if n not in new}
            for i in a.infolist():
                if i.filename in new:
                    if a.read(i) != b.read(i.filename):
                        ans.add(i.filename)
                    else:
                        self.assertEqual((i.date_time, i.compress_type), (new[i.filename].date_time, new[i.filename].compress_type))
            return ans

    def opf(self, path):
        with zipfile.ZipFile(path) as z:
            return z.read('OEBPS/content.opf').decode('utf-8')

    # Calibre's tags {{{
    def test_epub_2(self):
        done = self.fix(tags=True, version='2.0', meta=LEFTOVERS_2, files={'META-INF/calibre_bookmarks.txt': 'x'})
        self.assertEqual(done, ['Removed 5 calibre leftovers: timestamp, column pages, calibre ID, "made by calibre" note and reading places.'])
        self.assertEqual(self.changed(), {'OEBPS/content.opf', 'META-INF/calibre_bookmarks.txt'})
        gone = [x for x in self.opf(self.src).splitlines() if x not in self.opf(self.dest).splitlines()]
        self.assertEqual([x.strip() for x in gone], [x.strip() for x in LEFTOVERS_2.splitlines()[:4]])
        self.assertEqual(len(self.opf(self.dest).splitlines()), len(self.opf(self.src).splitlines()) - 4, 'no blank lines left behind')
        self.assertIn('calibre:series_index', self.opf(self.dest))
        self.assertEqual(audit.audit(self.dest).tags, [])

    def test_epub_3(self):
        options = dict(meta=LEFTOVERS_3, package=' prefix="ibooks: http://x/ calibre: https://calibre-ebook.com"',
                       items='<item id="t" href="nav.xhtml" media-type="application/xhtml+xml" properties="svg calibre:title-page"/>'
                             '<item id="u" href="nav.xhtml" media-type="application/xhtml+xml" properties="calibre:title-page"/>')
        self.fix(tags=True, **options)
        self.assertEqual(self.changed(), {'OEBPS/content.opf'})
        after = self.opf(self.dest)
        for gone in ('calibre', '#maker', '#role'):
            self.assertNotIn(gone, after)
        for kept in ('prefix="ibooks: http://x/"', 'refines="#who"', 'belongs-to-collection', 'properties="svg"', '<item id="u" href="nav.xhtml" media-type="application/xhtml+xml"/>',
                     'The Ferry &amp; the Tide', '\n    <dc:creator id="who">Ada Marsh</dc:creator>\n'):
            self.assertIn(kept, after)

    def test_prefix_on_its_own(self):
        self.fix(tags=True, package=' prefix="calibre: https://calibre-ebook.com"')
        self.assertIn('unique-identifier="uid">', self.opf(self.dest))

    def test_main_id_stays(self):
        self.fix(tags=True, uid='calibre:77', meta='<meta property="calibre:timestamp">x</meta>')
        self.assertIn('<dc:identifier id="uid">calibre:77</dc:identifier>', self.opf(self.dest))

    def test_windows_line_endings(self):
        book(self.src, meta=LEFTOVERS_3)
        raw = self.opf(self.src).replace('\n', '\r\n').encode('utf-8')
        out = fixes.without_tags(raw, 'uid')
        self.assertNotIn(b'calibre', out)
        self.assertEqual(out.count(b'\n'), out.count(b'\r\n'))

    def test_refuses_to_change_anything_else(self):
        raw = b'<package unique-identifier="uid"><metadata><meta name="calibre:rating" content="5"/><x/></metadata></package>'
        fixes.check_tags(raw, raw.replace(b'<meta name="calibre:rating" content="5"/>', b''), 'uid')
        self.assertRaises(fixes.FixError, fixes.check_tags, raw, raw.replace(b'<x/>', b''), 'uid')
        self.assertRaises(fixes.FixError, fixes.without_tags, 'x'.encode('utf-16'), 'uid')
    # }}}

    # Print colours {{{
    def test_cmyk_cover(self):
        # Pure cyan ink. On paper that's a mid blue, and a sum that ignores the colour profile makes it bright turquoise
        cover = picture(1200, 1800, 'CMYK', (255, 0, 0, 0), icc_profile=press_profile())
        done = self.fix(pictures=True, files={'OEBPS/cover.jpg': cover, 'OEBPS/map.jpg': picture(30, 40, 'CMYK')})
        self.assertEqual(done, ['Converted cover.jpg from CMYK to sRGB.'])
        self.assertEqual(self.changed(), {'OEBPS/cover.jpg'})
        with zipfile.ZipFile(self.dest) as z:
            im = Image.open(io.BytesIO(z.read('OEBPS/cover.jpg')))
            red, green, blue = im.convert('RGB').getpixel((600, 900))
        self.assertEqual((im.size, im.mode), ((1200, 1800), 'RGB'))
        self.assertTrue(red < 60 and 120 < green < 185 and blue > 180, (red, green, blue))
        report = audit.audit(self.dest)
        self.assertIn(('ok', '1200 \u00d7 1800 pixels, RGB (sRGB).'), dict(report.sections)['Cover'])
        self.assertEqual(fixes.fixable(report), (False, []))

    def test_colours_that_would_be_a_guess(self):
        self.assertRaisesRegex(fixes.FixError, 'no colour profile', fixes.to_srgb, picture(9, 9, 'CMYK'))
        self.assertRaisesRegex(fixes.FixError, 'damaged', fixes.to_srgb, picture(9, 9, 'CMYK', icc_profile=b'junk' * 50))
        self.assertRaisesRegex(fixes.FixError, 'already', fixes.to_srgb, picture(9, 9))
        report = audit.audit(book(self.src, files={'OEBPS/cover.jpg': picture(mode='CMYK')}))
        self.assertEqual(fixes.fixable(report), (False, []))
    # }}}

    def test_both_together(self):
        done = self.fix(tags=True, pictures=True, meta=LEFTOVERS_3, files={'OEBPS/cover.jpg': picture(mode='CMYK', icc_profile=press_profile())})
        self.assertEqual((len(done), self.changed()), (2, {'OEBPS/content.opf', 'OEBPS/cover.jpg'}))

    def test_books_that_are_left_alone(self):
        self.assertRaisesRegex(fixes.FixError, 'DRM', self.fix, tags=True, files={'META-INF/rights.xml': 'x'})
        book(self.src)
        with zipfile.ZipFile(self.src, 'a') as z:
            import warnings
            with warnings.catch_warnings():
                warnings.simplefilter('ignore')
                z.writestr('OEBPS/style.css', 'x')
        self.assertRaisesRegex(fixes.FixError, 'same name', fixes.make_copy, self.src, self.dest, tags=True)
        self.assertFalse(self.dest.exists())

    def test_a_bad_copy_is_noticed(self):
        self.fix(tags=True, meta=LEFTOVERS_3)
        b = audit.Book(self.src)
        with b.zip:
            new = {'OEBPS/content.opf': audit.Book(self.dest).read('OEBPS/content.opf')}
            fixes.check_copy(b, self.dest, new, set())
            self.assertRaises(fixes.FixError, fixes.check_copy, b, self.dest, {}, set())
            self.assertRaises(fixes.FixError, fixes.check_copy, b, self.dest, new, {'OEBPS/style.css'})


if __name__ == '__main__':
    unittest.main()
