# What the audit says about books with different histories and faults

import hashlib
import plistlib
import tempfile
import unittest
import zipfile
from pathlib import Path

import books
from books import STORY, book, chapter, page, picture, press_profile

import audit  # noqa: E402


class Audit(unittest.TestCase):

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def audit(self, **options):
        return audit.audit(book(self.folder / 'book.epub', **options))

    def lines(self, report, section=None, *levels):
        return [text for title, lines in report.sections if section in (None, title) for level, text in lines if not levels or level in levels]

    def says(self, report, *wanted, section=None, level=None):
        lines = self.lines(report, section, *([level] if level else []))
        for w in wanted:
            self.assertTrue(any(w in x for x in lines), f'{w!r} not in {lines}')

    def verdict(self, wanted, *says, **options):
        r = self.audit(**options)
        self.assertEqual(r.verdict, wanted, self.lines(r))
        self.says(r, *says, section='Marks inside')
        return r

    # The verdict {{{
    def test_original(self):
        r = self.audit()
        self.assertEqual((r.verdict, r.sure, r.problems, r.tags, r.cmyk), ('Original', True, [], [], []))
        self.assertEqual(self.lines(r, None, 'warn', 'bad'), [])
        self.assertEqual(r.details, {'title': 'The Ferry & the Tide', 'authors': ['Ada Marsh'], 'publisher': 'Harbour Press', 'isbn': books.ISBN, 'version': '3'})
        self.assertEqual((r.cover.width, r.cover.height, r.cover.colours, r.cover.declared), (1200, 1800, 'RGB', True))
        self.says(r, '6 pages in order, and the contents list (6 entries)', section='Reading order', level='ok')

    def test_nothing_to_go_on(self):
        r = self.audit(publisher='', isbn='')
        self.assertEqual((r.verdict, r.sure), ('Original', False))
        self.assertIn('homemade', r.summary)
        for evidence in ({'publisher': ''}, {'isbn': ''}, {'publisher': '', 'isbn': '', 'meta': '<meta name="generator" content="Adobe InDesign 18.1"/>'},
                         {'publisher': '', 'isbn': '', 'files': {'OEBPS/ch02.xhtml': page(STORY, '<meta name="Adept.resource" value="x"/>')}}):
            with self.subTest(evidence=evidence):
                self.assertTrue(self.audit(**evidence).sure)

    def test_calibre_conversion(self):
        files = {f'OEBPS/ch{n:02}.xhtml': page(f'<p class="calibre{n}">{STORY}</p>') for n in range(1, 7)}
        r = self.verdict('Converted', "Calibre's converter built the pages. It leaves style names like calibre1, and they're on 6 of 7 pages.", files=files)
        self.assertIn("publisher's own formatting is gone", r.summary)
        self.verdict('Converted', "they're in style.css", files={'OEBPS/style.css': '.calibre { display: block }\n.pcalibre1 { margin: 0 }'})

    def test_kindle(self):
        for says, options in (
            ('Kindle position links (on 1 of 7 pages)', {'files': {'OEBPS/ch02.xhtml': page(f'<p id="filepos123">{STORY}</p>')}}),
            ('mbp:pagebreak', {'files': {'OEBPS/ch02.xhtml': page(f'<mbp:pagebreak/><p>{STORY}</p>')}}),
            ('mbp:pagebreak', {'files': {'OEBPS/ch02.xhtml': page(f'<div class="mbp_pagebreak"/><p>{STORY}</p>')}}),
            ("Amazon's own codes", {'files': {'OEBPS/ch02.xhtml': page(f'<p aid="1A2B">{STORY}</p>')}}),
            ("Amazon's own codes", {'files': {'OEBPS/ch02.xhtml': page('<p><a href="kindle:pos:fid:0001:off:0000000000">x</a></p>')}}),
            ('notes from KindleUnpack in content.opf', {'meta': '<!-- BEGIN INFORMATION ONLY <meta name="ASIN" content="B0"/> END INFORMATION ONLY -->'}),
            ('the file names KindleUnpack uses', {'files': {'OEBPS/Text/part0001.xhtml': page('x'), 'OEBPS/Styles/style0001.css': 'p {}'}}),
            ("Amazon's KFX format", {'files': {'OEBPS/image_rsrc1AB.jpg': picture(10, 10)}}),
        ):
            with self.subTest(says=says):
                self.assertIn('Kindle book', self.verdict('Converted', says, **options).summary)

    def test_other_converters(self):
        for says, options in (
            ('from a scan with ABBYY FineReader 12', {'meta': '<meta name="generator" content="ABBYY FineReader 12"/>'}),
            ('made with pandoc', {'files': {'OEBPS/ch02.xhtml': page(STORY, '<meta name="generator" content="pandoc"/>')}}),
            ('Microsoft Word document', {'files': {f'OEBPS/ch{n:02}.xhtml': page(f'<p class="MsoNormal">{STORY}<o:p></o:p></p>') for n in range(1, 7)}}),
            ("tags that don't exist in ebooks: <sentence>", {'files': {'OEBPS/ch02.xhtml': page('<sentence>A.</sentence>' * 30)}}),
            ('It broke the first line on 6 of 7 pages', {'files': {f'OEBPS/ch{n:02}.xhtml': '<!--?xml version="1.0"?-->' + chapter(n).split('?>')[1] for n in range(1, 7)}}),
        ):
            with self.subTest(says=says):
                self.verdict('Converted', says, **options)

    def test_edited(self):
        r = self.verdict('Edited', 'saved in Sigil 2.3.1', meta='<meta name="Sigil version" content="2.3.1"/>')
        self.assertIn('may include the pages', r.summary)
        self.assertFalse(r.details_only)
        self.verdict('Edited', 'saved in Sigil, an EPUB editor', files={'OEBPS/ch02.xhtml': page(f'<p class="sgc-1">{STORY}</p>')})
        self.verdict('Edited', 'added a page about the book (ch02.xhtml)', files={'OEBPS/ch02.xhtml': page('x', '<meta name="calibre-content" content="jacket"/>')})

    def test_only_the_details(self):
        for says, options in (
            ('It left 2 tags in content.opf: timestamp and rating', {'version': '2.0', 'meta': '<meta name="calibre:timestamp" content="x"/><opf:meta content="8" name="calibre:rating"/>'}),
            ('calibre ID', {'meta': '<dc:identifier opf:scheme="calibre">123</dc:identifier>'}),
            ('calibre ID', {'meta': '<dc:identifier>calibre:29</dc:identifier>'}),
            ('"made by calibre" note', {'meta': '<dc:contributor>calibre (9.21.0) [https://calibre-ebook.com]</dc:contributor>'}),
            ('prefix', {'package': ' prefix="calibre: https://calibre-ebook.com"'}),
            ('its own cover page (ch01.xhtml)', {'files': {'OEBPS/ch01.xhtml': page('x', '<meta name="calibre:cover" content="true"/>')}}),
            ('rebuilt the contents list', {'files': {'OEBPS/toc.ncx': '<ncx><head><meta content="calibre (7.6.0)" name="dtb:generator"/></head></ncx>'}}),
            ("worth keeping", {'version': '2.0', 'meta': '<meta name="calibre:series" content="Oz"/><meta name="calibre:series_index" content="1"/>'}),
        ):
            with self.subTest(says=says):
                r = self.verdict('Edited', says, **options)
                self.assertIn('pages look untouched', r.summary)
                self.assertTrue(r.details_only)

    def test_apple_series(self):
        def apple(**keys):
            return {'iTunesMetadata.plist': plistlib.dumps(dict({'itemId': 1, 'seriesAdamId': 2, 'seriesTitle': 'The Tides & Co', 'seriesSequenceNumber': '2.5'}, **keys))}
        wanted = "Edited for Apple series: Apple's numbers were added, so it stacks in Apple Books as book 2.5 of The Tides & Co."
        r = self.verdict('Edited', files=apple())
        self.assertEqual((r.apple, r.details_only), (('The Tides & Co', '2.5'), True))
        self.assertEqual(r.sections[0][1][0], ('apple', wanted))
        self.assertIn('stacks in Apple Books as book 2.5 of The Tides & Co. The publisher\'s pages look untouched.', r.summary)
        self.assertFalse(any('no marks' in x for x in self.lines(r)))
        # It shows up whatever else happened to the book, and never hides that
        r = self.verdict('Converted', wanted, files=dict(apple(), **{'OEBPS/style.css': '.calibre1 { margin: 0 }'}))
        self.assertEqual((r.apple[0], r.details_only), ('The Tides & Co', False))
        r = self.verdict('Edited', wanted, files=apple(), meta='<meta name="Sigil version" content="2.3.1"/>')
        self.assertEqual((bool(r.apple), r.details_only), (True, False))
        r = self.verdict('Edited', wanted, 'saved again', files=apple(), dates={'OEBPS/ch03.xhtml': (2023, 6, 7, 0, 0, 0)})
        self.assertFalse(r.details_only)
        self.assertEqual(self.audit(files=apple(seriesTitle='', seriesSequenceNumber='')).apple, ('', ''))
        self.assertIn('so it stacks in Apple Books.', self.lines(self.audit(files=apple(seriesTitle='')))[0])
        for none in (apple(seriesAdamId=0), apple(purchaseDate='x'), {}):
            self.assertIsNone(self.verdict('Original', files=none).apple)

    def test_kobo_code_taken_out(self):
        # What's left when someone cleans the pages of a Kobo book but misses the contents page
        r = self.verdict('Edited', "Kobo's own code was taken out of the pages", 'only on 1 of 7 pages',
                         files={'OEBPS/ch04.xhtml': page(STORY, '<!-- kobo-style --><script type="text/javascript" src="kobo.js"></script>')})
        self.assertFalse(r.details_only)
        self.assertIn('that includes the pages', r.summary)
        self.assertFalse(any("It has Kobo's own code" in x for x in self.lines(r)))
        self.assertIn('may include the pages', self.verdict('Edited', meta='<meta name="Sigil version" content="2.3.1"/><meta name="calibre:timestamp" content="x"/>').summary)

    def test_pages_saved_later(self):
        late = {'OEBPS/ch03.xhtml': (2023, 6, 7, 0, 0, 0), 'OEBPS/content.opf': (2023, 6, 7, 0, 0, 0), 'OEBPS/nav.xhtml': (2023, 6, 7, 0, 0, 0)}
        tag = '<meta name="calibre:timestamp" content="x"/>'
        r = self.verdict('Edited', '1 page of text was saved again on 7 June 2023, after the rest (2 January 2020): ch03.xhtml.', meta=tag, dates=late)
        self.assertIn('may include the pages', r.summary)
        self.verdict('Original', 'saved again on 7 June 2023', dates=late)  # the publisher could have done it
        del late['OEBPS/ch03.xhtml']
        self.assertIn('pages look untouched', self.verdict('Edited', meta=tag, dates=late).summary)

    def test_dates_that_disagree(self):
        r = self.verdict('Edited', 'content.opf says it was changed on 30 December 2026, but the file itself is from 2 January 2020', modified='2026-12-30')
        self.assertTrue(r.details_only)
        filled_in = {'OEBPS/content.opf': (1980, 1, 1, 0, 0, 0)}
        for fine in ({'modified': '2012-05-06'}, {'modified': '2020-06-01'}, {'modified': '2020-13-45'}, {'modified': 'soon'}, {'modified': '2026-12-30', 'dates': filled_in}):
            with self.subTest(fine=fine):
                self.verdict('Original', **fine)

    def test_shops_and_viewers_change_nothing(self):
        head = '<meta name="Adept.expected.resource" content="urn:uuid:x"/>'
        self.verdict('Original', "Adobe's system", files={'OEBPS/ch02.xhtml': page(STORY, head)})
        kobo = {f'OEBPS/ch{n:02}.xhtml': page(f'<p><span class="koboSpan" id="kobo.1.1">{STORY}</span></p>') for n in range(1, 7)}
        self.verdict('Original', "It has Kobo's own code on 6 of 7 pages.", files=kobo)
        self.verdict('Original', "Google's page markers", files={'OEBPS/ch02.xhtml': page(f'<a id="GBS.0001.01"/><p>{STORY}</p>')})
        self.verdict('Original', "Apple's store", files={'iTunesMetadata.plist': plistlib.dumps({'itemId': 1, 'purchaseDate': 'x'})})
        self.verdict('Original', 'reading place', files={'META-INF/calibre_bookmarks.txt': 'x'})
        for odd in (b'', b'junk', plistlib.dumps([1, 2]), plistlib.dumps(7)):
            self.verdict('Original', files={'iTunesMetadata.plist': odd})

    def test_the_story_is_not_evidence(self):
        text = '&lt;p class="calibre1"&gt; and &lt;mbp:pagebreak/&gt; id="filepos1" &lt;sentence&gt; Sigil version calibre:cover kindle:pos MsoNormal pandoc '
        r = self.verdict('Original', files={'OEBPS/ch02.xhtml': page(f'<p title="a &gt; b">{text * 30}</p>', '<!-- calibre1 filepos -->')},
                         meta='<dc:description>Made with calibre (9.21) and ABBYY FineReader</dc:description>')
        self.assertEqual(self.lines(r, None, 'warn', 'bad'), [])
    # }}}

    # Reading order {{{
    def order(self, *says, **options):
        r = self.audit(**options)
        self.says(r, *says, section='Reading order')
        self.assertFalse(self.lines(r, 'Reading order', 'ok'))
        return r

    def test_reading_order(self):
        names = [f'ch{n:02}.xhtml' for n in range(1, 7)]
        self.order("1 page of text isn't in the reading order, so readers skip it: ch04.xhtml.", spine=names[:3] + names[4:])
        self.order("8 pages of text aren't in the reading order", chapters=10, spine=['ch01.xhtml', 'ch02.xhtml'])
        self.order('1 entry in the contents list goes nowhere: Lost.', toc=[('Chapter 1', 'ch01.xhtml'), ('Lost', 'gone.xhtml')])
        self.order('"Chapter 3" is listed after "Chapter 4", but it comes first in the book.', toc=[(f'Chapter {n}', f'ch{n:02}.xhtml') for n in (1, 2, 4, 3, 5, 6)])
        self.order('ch02.xhtml is in the reading order twice.', spine=names[:2] + names[1:])
        self.order('There is no contents list.', toc=[])
        self.order('has no reading order', spine=[])
        self.order('1 page in the reading order is missing from the file.', drop=['OEBPS/ch03.xhtml'])

    def test_missing_chapters(self):
        def gaps(labels):
            return audit.missing_chapters([audit.Entry(t, 'x', '', 1) for t in labels])
        self.assertEqual(gaps(['Chapter 1', 'Chapter 2', 'Chapter 3', 'Chapter 5', 'Chapter 6']),
                         ['The contents list goes from "Chapter 3" to "Chapter 5", so chapter 4 may be missing.'])
        self.assertEqual(len(gaps(['Cover', 'I', 'II', 'IV', 'V', 'VI', 'VII'])), 1)
        self.assertIn('so chapters 4, 5 and 6 may be missing', gaps(['Chapter One: Rain', 'Chapter Two', 'Chapter Three', 'Chapter Seven', 'Chapter Eight'])[0])
        swapped = [f'{n}. A Walk' for n in [*range(1, 20), 21, 20, *range(22, 31)]]
        self.assertIn('In the contents list, "20. A Walk" comes after "21. A Walk".', gaps(swapped))
        for fine in (['1', '2', '3', '4', '5', '1', '2', '3'], ['Chapter 1', 'Chapter 2', 'Interlude', 'Chapter 4', 'Chapter 5', 'Chapter 6'], ['I Fall', 'C. Smith', 'V', 'X', 'I', 'L'],
                     ['1984', '2001', 'Room 101', '13 Clocks', '7 Days'], ['Chapter 1', 'Chapter 9'], ['One', 'Day', 'Seven', 'Nine', 'Twelve', 'Fifty', 'Two', 'Ninety']):
            with self.subTest(fine=fine):
                self.assertEqual(gaps(fine), [])

    def test_numbers(self):
        for label, n in (('Chapter 12', 12), ('XLVIII', 48), ('Chapter XIV', 14), ('Twenty-One', 21), ('chapter forty two: On', 42), ('7. The Hike', 7), ('IX: Home', 9)):
            self.assertEqual(audit.chapter_number(label)[1], n, label)
        for label in ('I Accidentally Won', '21st Birthday', '1,000 Ships', '3.5', 'One Day', 'Prologue', ''):
            self.assertIsNone(audit.chapter_number(label), label)

    def test_pages_sorted_like_words(self):
        names = [f'part{n}.xhtml' for n in range(1, 13)]
        items = ''.join(f'<item id="{n[:-6]}" href="{n}" media-type="application/xhtml+xml"/>' for n in names)
        files = {f'OEBPS/{n}': chapter(i) for i, n in enumerate(names, 1)}
        self.order('sorted like words, not numbers, so part2.xhtml comes after part12.xhtml.', items=items, files=files, spine=sorted(names), toc=[], chapters=0)
        self.assertFalse(any('sorted' in x for x in self.lines(self.audit(items=items, files=files, spine=names, toc=[('A', 'part1.xhtml')], chapters=0))))
    # }}}

    # Links, pictures and fonts {{{
    def links(self, *says, level='bad', **options):
        r = self.audit(**options)
        self.says(r, *says, section='Links, pictures and fonts', level=level)
        return r

    def test_broken_links(self):
        self.links("1 picture isn't in the book: map.jpg (used in ch02.xhtml).", files={'OEBPS/ch02.xhtml': page('<img src="map.jpg"/>')})
        self.links("1 style sheet isn't in the book: style.css (used in ch01.xhtml and 6 more). That formatting is lost.", drop=['OEBPS/style.css'])
        self.links("1 picture isn't in the book: paper.png (used in style.css)", files={'OEBPS/style.css': "body { background: url('paper.png') }"})
        self.links("1 font isn't in the book: a.otf", level='note', files={'OEBPS/style.css': '@font-face { src: url(a.otf) }'})
        self.links("1 script isn't in the book: kobo.js", level='note', files={'OEBPS/ch02.xhtml': page(STORY, '<script src="kobo.js"></script>')})
        self.links('1 link inside the book goes nowhere: ch02.xhtml to ch03.xhtml#gone.', level='warn', files={'OEBPS/ch02.xhtml': page('<a href="ch03.xhtml#gone">x</a>')})
        self.links("1 file listed in content.opf isn't in the book: x.jpg.", level='warn', items='<item id="x" href="x.jpg" media-type="image/jpeg"/>')
        self.links('different capitals', files={'OEBPS/ch02.xhtml': page('<img src="COVER.jpg"/>')})

    def test_links_that_work(self):
        body = ('<a href="ch03.xhtml#top">x</a><a href="#here">x</a><p id="here"/><a href="https://example.com/x">x</a><img src="my%20map.jpg"/><img src="caf\u00e9.jpg"/>'
                '<img src="data:image/png;base64,AA"/><a href="ch03.xhtml#xywh=percent:0,0,50,50">x</a><!-- <img src="old.jpg"/> -->'
                '<a href="#after">x</a><script src="style.css"/><p id="after"/><script>if (a < b) document.write("<img src=no.jpg>")</script>')
        r = self.links('all working', level='ok', files={'OEBPS/ch02.xhtml': page(body), 'OEBPS/my map.jpg': picture(9, 9), 'OEBPS/cafe\u0301.jpg': picture(9, 9)})
        self.assertEqual(self.lines(r, None, 'warn', 'bad'), [])

    def test_damaged_inside(self):
        path = book(self.folder / 'book.epub')
        with zipfile.ZipFile(path) as z:
            start = z.getinfo('OEBPS/ch02.xhtml').header_offset
        raw = bytearray(path.read_bytes())
        raw[start + 60:start + 90] = b'\0' * 30
        path.write_bytes(raw)
        self.says(audit.audit(path), "1 file inside can't be read, so the download may be damaged: ch02.xhtml.", section='Links, pictures and fonts')

    def test_fonts(self):
        font = b'OTTO' + bytes(range(256)) * 8
        idpf, adobe = 'http://www.idpf.org/2008/embedding', 'http://ns.adobe.com/pdf/enc#RC'
        keys = {idpf: (hashlib.sha1(books.UUID.encode()).digest(), 1040), adobe: (bytes.fromhex(books.UUID[9:].replace('-', '')), 1024)}

        def note(how):
            return ('<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container" xmlns:e="http://www.w3.org/2001/04/xmlenc#"><e:EncryptedData>'
                    f'<e:EncryptionMethod Algorithm="{how}"/><e:CipherData><e:CipherReference URI="OEBPS/a.otf"/></e:CipherData></e:EncryptedData></encryption>')

        def scramble(how):
            key, size = keys[how]
            return bytes(b ^ key[i % len(key)] for i, b in enumerate(font[:size])) + font[size:]
        self.links('1 font, and it can be read.', level='ok', files={'OEBPS/a.otf': font})
        for how in keys:
            with self.subTest(how=how):
                files = {'OEBPS/a.otf': scramble(how), 'META-INF/encryption.xml': note(how)}
                r = self.links('The publisher scrambled it, which is normal, and it unlocks properly.', level='ok', files=files)
                self.assertEqual(r.verdict, 'Original')
                r = self.links("won't unlock", level='warn', files=files, uid='urn:uuid:00000000-0000-0000-0000-000000000001')
                self.assertEqual(r.verdict, 'Edited')
        r = self.links('nothing in the book says how to unlock it', level='warn', files={'OEBPS/a.otf': scramble(idpf)})
        self.assertEqual(r.verdict, 'Original')
    # }}}

    # Cover {{{
    def cover(self, *says, level=None, **options):
        r = self.audit(**options)
        self.says(r, *says, section='Cover', level=level)
        return r

    def test_cover(self):
        self.cover('999 \u00d7 1500 pixels', 'under 1000 pixels wide', files={'OEBPS/cover.jpg': picture(999, 1500)})
        self.assertFalse(self.lines(self.cover('1000 \u00d7 1500', files={'OEBPS/cover.jpg': picture(1000, 1500)}), 'Cover', 'warn'))
        self.cover('1200 \u00d7 1800 pixels, Greyscale', files={'OEBPS/cover.jpg': picture(mode='L')})
        self.cover("doesn't say which picture is its cover", level='warn', cover_item='')
        self.cover('1200 \u00d7 1800 pixels, RGB', level='ok', cover_item='', meta='<meta name="cover" content="cover"/>')
        self.cover("There's no cover picture.", cover_item='', files={'OEBPS/ch01.xhtml': chapter(1)})
        self.cover("can't be read", files={'OEBPS/cover.jpg': b'\xff\xd8 not really'})

    def test_print_colours(self):
        r = self.cover('1200 \u00d7 1800 pixels, CMYK (Test press).', 'needs converting to sRGB', files={'OEBPS/cover.jpg': picture(mode='CMYK', icc_profile=press_profile())})
        self.assertEqual(r.cmyk, [('OEBPS/cover.jpg', True)])
        r = self.cover('CMYK (no colour profile)', "nothing says what its colours should be", files={'OEBPS/cover.jpg': picture(mode='CMYK')})
        self.assertEqual(r.cmyk, [('OEBPS/cover.jpg', False)])
        r = self.cover('1 picture in the book is CMYK: map.jpg.', level='note', files={'OEBPS/map.jpg': picture(50, 50, 'CMYK')})
        self.assertEqual(r.cmyk, [('OEBPS/map.jpg', False)])
    # }}}

    # Files that are not ordinary books {{{
    def test_locked(self):
        for name, data in (('META-INF/rights.xml', 'x'), ('META-INF/encryption.xml', '<encryption><EncryptedData><EncryptionMethod Algorithm="http://www.w3.org/2001/04/xmlenc#aes128-cbc"/>'
                                                           '<CipherData><CipherReference URI="OEBPS/ch01.xhtml"/></CipherData></EncryptedData></encryption>')):
            r = self.audit(files={name: data})
            self.assertEqual((r.verdict, r.sections), ('Locked', []))

    def test_not_a_book(self):
        good = book(self.folder / 'good.epub').read_bytes()
        with zipfile.ZipFile(self.folder / 'outer.zip', 'w') as z:
            z.writestr('Book/x.epub', good)
        for data, says in ((b'', 'empty'), (b'%PDF-1.7', 'a PDF'), (b'x' * 60 + b'BOOKMOBI' + b'x' * 60, 'a Kindle book'), (b'Rar!\x1a\x07', 'a RAR archive'),
                           (b'\n<!DOCTYPE html><html>', 'a web page'), (good[:len(good) // 2], "didn't finish downloading"), (b'hello', "isn't an EPUB"),
                           ((self.folder / 'outer.zip').read_bytes(), 'with an EPUB inside it')):
            with self.subTest(says=says):
                path = self.folder / 'x.epub'
                path.write_bytes(data)
                r = audit.audit(path)
                self.assertEqual(r.verdict, "Won't open")
                self.assertIn(says, r.summary)
        r = self.audit(drop=['OEBPS/content.opf'])
        self.assertEqual(r.verdict, "Won't open")
    # }}}


if __name__ == '__main__':
    unittest.main()
