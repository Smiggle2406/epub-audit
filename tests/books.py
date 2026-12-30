# Makes tiny EPUBs for the tests, starting from one that looks like it came straight from a publisher

import datetime
import io
import struct
import sys
import zipfile
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'plugin'))

ISBN = '9780306406157'
UUID = 'urn:uuid:1b4e28ba-2fa1-11d2-883f-0016d3cca427'
CONTAINER = '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="OEBPS/content.opf"/></rootfiles></container>'
STORY = 'The ferry left at six and nobody waved. ' * 16


def picture(width=1200, height=1800, mode='RGB', colour=None, **more):
    out = io.BytesIO()
    Image.new(mode, (width, height), colour or (0 if mode in 'L' else (40, 90, 140) if mode == 'RGB' else (255, 0, 0, 0))).save(out, 'JPEG', **more)
    return out.getvalue()


def page(body, head=''):
    return ('<?xml version="1.0" encoding="utf-8"?>\n<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
            f'<head><title>T</title><link rel="stylesheet" type="text/css" href="style.css"/>{head}</head><body>{body}</body></html>')


def chapter(n, extra=''):
    return page(f'<h1 id="top">Chapter {n}</h1><p class="indent">{STORY}</p>{extra}')


def book(path, chapters=6, version='3.0', meta='', package='', files=None, drop=(), spine=None, labels=None, toc=None, items='', uid=UUID,
         publisher='<dc:publisher>Harbour Press</dc:publisher>', isbn=f'<dc:source>{ISBN}</dc:source>', dates=None, cover_item='properties="cover-image"', modified='2020-01-02'):
    ' Write an EPUB. files adds or replaces files, and drop leaves some out '
    names = [f'ch{n:02}.xhtml' for n in range(1, chapters + 1)]
    spine = names if spine is None else spine
    toc = list(zip(labels or [f'Chapter {n}' for n in range(1, chapters + 1)], names)) if toc is None else toc
    manifest = ''.join(f'<item id="{n[:-6]}" href="{n}" media-type="application/xhtml+xml"/>' for n in names)
    opf = f'''<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" xmlns:opf="http://www.idpf.org/2007/opf" version="{version}" unique-identifier="uid"{package}>
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:identifier id="uid">{uid}</dc:identifier>
    <dc:title>The Ferry &amp; the Tide</dc:title>
    <dc:creator id="who">Ada Marsh</dc:creator>
    <dc:language>en</dc:language>
    {publisher}{isbn}
    {meta}
    <meta property="dcterms:modified">{modified}T03:04:05Z</meta>
  </metadata>
  <manifest>
    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>
    <item id="css" href="style.css" media-type="text/css"/>
    <item id="cover" href="cover.jpg" media-type="image/jpeg" {cover_item}/>
    {manifest}{items}
  </manifest>
  <spine>{''.join(f'<itemref idref="{n.rpartition(".")[0]}"/>' for n in spine)}</spine>
</package>'''
    nav = page('<nav epub:type="toc"><ol>' + ''.join(f'<li><a href="{n}">{t}</a></li>' for t, n in toc) + '</ol></nav>')
    inside = {'mimetype': 'application/epub+zip', 'META-INF/container.xml': CONTAINER, 'OEBPS/content.opf': opf, 'OEBPS/nav.xhtml': nav,
              'OEBPS/style.css': 'p.indent { text-indent: 1em }', 'OEBPS/cover.jpg': picture()}
    inside.update({f'OEBPS/{n}': chapter(i, '<p><img src="cover.jpg" alt=""/></p>' if i == 1 else '') for i, n in enumerate(names, 1)})
    inside.update(files or {})
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as z:
        for name, data in inside.items():
            if name in drop:
                continue
            i = zipfile.ZipInfo(name, (dates or {}).get(name, (2020, 1, 2, 3, 4, 6)))
            i.compress_type = zipfile.ZIP_STORED if name == 'mimetype' else zipfile.ZIP_DEFLATED
            z.writestr(i, data)
    return path


def press_profile(name='Test press'):
    ' A small made-up colour profile for a printing press, because the real ones belong to other people '
    # What each mix of cyan, magenta, yellow and black ink looks like on paper, as L, a and b
    inks = {(0, 0, 0): (95, 0, 0), (1, 0, 0): (55, -37, -50), (0, 1, 0): (48, 74, -3), (0, 0, 1): (89, -5, 93), (1, 1, 0): (24, 22, -46),
            (1, 0, 1): (50, -65, 27), (0, 1, 1): (47, 68, 48), (1, 1, 1): (23, 0, 0)}
    grid = b''
    for c in (0, 1):
        for m in (0, 1):
            for y in (0, 1):
                for k in (0, 1):
                    light, a, b = (10, 0, 0) if k else inks[c, m, y]
                    grid += bytes((round(light * 2.55), a + 128, b + 128))
    straight = bytes(range(256))
    unit = b''.join(struct.pack('>i', x) for x in (65536, 0, 0, 0, 65536, 0, 0, 0, 65536))
    table = b'mft1\0\0\0\0' + bytes((4, 3, 2, 0)) + unit + straight * 4 + grid + straight * 3
    text = name.encode('ascii') + b'\0'
    tags = {b'desc': b'desc\0\0\0\0' + struct.pack('>I', len(text)) + text + b'\0' * 78, b'cprt': b'text\0\0\0\0No rights reserved\0',
            b'wtpt': b'XYZ \0\0\0\0' + struct.pack('>iii', 0xF6D6, 0x10000, 0xD32D), b'A2B0': table}
    at, index, body = 132 + 12 * len(tags), b'', b''
    for tag, data in tags.items():
        data += b'\0' * (-len(data) % 4)
        index += struct.pack('>4sII', tag, at + len(body), len(data))
        body += data
    today = datetime.date(2026, 1, 1)
    head = struct.pack('>I4sI4s4s4s6H4s', at + len(body), b'\0' * 4, 0x02400000, b'prtr', b'CMYK', b'Lab ', today.year, 1, 1, 0, 0, 0, b'acsp')
    head += b'\0' * 28 + struct.pack('>iii', 0xF6D6, 0x10000, 0xD32D)
    return head + b'\0' * (128 - len(head)) + struct.pack('>I', len(tags)) + index + body
