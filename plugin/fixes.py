__license__ = 'GPL v3'
__copyright__ = '2026, Smiggle2406'

# Makes a corrected copy of an EPUB. The book itself is only ever read, and everything that isn't being fixed is copied
# across byte for byte.

import html
import io
import re
import time
import zipfile

from PIL import Image, ImageOps

try:
    from calibre_plugins.epub_audit import audit
except ImportError:  # the tests run without calibre
    import audit

ELEMENT = re.compile(r'''<(?:[\w.-]+:)?(meta|identifier|contributor)\b((?:[^<>"']|"[^"]*"|'[^']*')*?)(?:/>|>([^<]*)</(?:[\w.-]+:)?\1\s*>)''')
PACKAGE = re.compile(r'''<(?:[\w.-]+:)?package\b(?:[^<>"']|"[^"]*"|'[^']*')*>''')


class FixError(Exception):
    pass


# Calibre's tags {{{
def attributes(text):
    return {k.rpartition(':')[2]: html.unescape(v1 or v2) for k, v1, v2 in audit.ATTR.findall(text)}


def cut(text, spans):
    ' Take pieces out of the text, along with the line a piece was on if nothing else was there '
    for start, end in sorted(spans, reverse=True):
        line = text.rfind('\n', 0, start) + 1
        after = re.compile(r'[ \t]*\r?\n').match(text, end)
        if after and not text[line:start].strip():
            start, end = line, after.end()
        text = text[:start] + text[end:]
    return text


def without_tags(raw, main_id):
    ' The contents file with calibre\'s leftovers taken out. Nothing else in it changes '
    if raw[:2] in (b'\xff\xfe', b'\xfe\xff'):
        raise FixError("The contents file is stored in an unusual way (UTF-16), so its tags can't be removed safely.")
    text = raw.decode('utf-8')
    found = [(m.span(), m.group(1), attributes(m.group(2)), audit.clean(html.unescape(m.group(3) or ''))) for m in ELEMENT.finditer(text)]
    gone = [f for f in found if audit.leftover(*f[1:], main_id)]
    while True:  # lines that describe something that's going have to go with it
        ids = {'#' + f[2]['id'] for f in gone if f[2].get('id')}
        more = [f for f in found if f not in gone and f[2].get('refines') in ids]
        if not more:
            break
        gone += more
    text = cut(text, [f[0] for f in gone])

    def label(m):
        kept = [t for t in m.group(2).split() if t != 'calibre:title-page']
        return f'{m.group(1)}"{" ".join(kept)}"' if kept else ''
    text = re.sub(r'(\sproperties=)"([^"]*\bcalibre:title-page\b[^"]*)"', label, text)
    if not re.search(r'(?:property|properties)="[^"]*\bcalibre:', text):
        def prefix(m):
            kept = re.sub(r'\s+', ' ', re.sub(r'(?:^|(?<=\s))calibre:\s*\S+', '', m.group(2))).strip()
            return f'{m.group(1)}"{kept}"' if kept else ''
        text = PACKAGE.sub(lambda p: re.sub(r'(\sprefix=)"([^"]*\bcalibre:[^"]*)"', prefix, p.group(0)), text, count=1)
    check_tags(raw, text.encode('utf-8'), main_id)
    return text.encode('utf-8')


def outline(raw, main_id):
    ' Everything in the contents file apart from calibre\'s leftovers, to compare two versions of it '
    root = audit.parse(raw)
    skip, ids = set(), set()
    for el in root.iter('{*}meta', '{*}identifier', '{*}contributor'):
        attrs = {k.rpartition('}')[2]: v for k, v in el.attrib.items()}
        if audit.leftover(el.tag.rpartition('}')[2], attrs, audit.clean(''.join(el.itertext())), main_id):
            skip.add(el), ids.add('#' + (el.get('id') or '?'))
    before = None
    while before != len(skip):
        before = len(skip)
        for el in root.iter('{*}meta'):
            if el.get('refines') in ids:
                skip.add(el), ids.add('#' + (el.get('id') or '?'))
    ans = []
    for el in root.iter():
        if el in skip:
            continue
        attrs = dict(el.attrib)
        if 'calibre:title-page' in attrs.get('properties', ''):
            attrs['properties'] = ' '.join(t for t in attrs['properties'].split() if t != 'calibre:title-page')
        if 'prefix' in attrs:
            attrs['prefix'] = ' '.join(re.sub(r'calibre:\s*\S+', '', attrs['prefix']).split())
        ans.append((el.tag, sorted((k, v) for k, v in attrs.items() if v or k not in ('properties', 'prefix')), audit.clean(el.text)))
    return ans


def check_tags(old, new, main_id):
    if outline(old, main_id) != outline(new, main_id):
        raise FixError("The tags couldn't be removed without changing something else, so the book was left alone.")
# }}}


# Print colours {{{
def with_lcms(im, icc):
    from PIL import ImageCms
    srgb = ImageCms.createProfile('sRGB')
    try:
        # Relative colorimetric with black point compensation. Older versions of Pillow have other names for these numbers
        im = ImageCms.profileToProfile(im, ImageCms.ImageCmsProfile(io.BytesIO(icc)), srgb, renderingIntent=1, outputMode='RGB', flags=0x2000)
    except (ImageCms.PyCMSError, OSError) as e:
        raise FixError("This picture's colour profile is damaged, so its colours would be a guess.") from e
    return im, ImageCms.ImageCmsProfile(srgb).tobytes()


def with_qt(raw):
    ' The same conversion with Qt 6.8 or later, for copies of calibre that come without lcms '
    from qt.core import QColorSpace, QImage
    im, srgb = QImage.fromData(raw), QColorSpace(QColorSpace.NamedColorSpace.SRgb)
    if im.format() != getattr(QImage.Format, 'Format_CMYK8888', None) or not im.colorSpace().isValid():
        raise FixError("This version of calibre can't convert print colours. A newer one can.")
    im = im.convertedToColorSpace(srgb, QImage.Format.Format_RGB888)
    bits = im.constBits()
    bits.setsize(im.sizeInBytes())
    return Image.frombytes('RGB', (im.width(), im.height()), bytes(bits), 'raw', 'RGB', im.bytesPerLine()), bytes(srgb.iccProfile())


def to_srgb(raw):
    ' A CMYK picture as an sRGB one of the same size, converted through its own colour profile '
    im = Image.open(io.BytesIO(raw))
    icc = im.info.get('icc_profile')
    if im.mode != 'CMYK':
        raise FixError('This picture is already in screen colours.')
    if not icc:
        raise FixError("This picture has no colour profile, so its colours would be a guess.")
    try:
        im, srgb = with_lcms(im, icc)
    except ImportError:
        im, srgb = with_qt(raw)
    out = io.BytesIO()
    ImageOps.exif_transpose(im).save(out, 'JPEG', quality=95, subsampling=0, optimize=True, icc_profile=srgb)
    return out.getvalue()
# }}}


def fixable(report):
    ' (whether there are tags to remove, the pictures that can be converted) '
    return bool(report.tags), [name for name, has_profile in report.cmyk if has_profile]


def make_copy(src, dest, tags=False, pictures=False):
    ' Write a corrected copy of src to dest and check it. Returns what was done, as lines to show '
    book = audit.Book(src)
    with book.zip:
        if book.locked:
            raise FixError('This copy is locked with DRM, so it was left alone.')
        if len(book.names) != len(set(book.names)):
            raise FixError('Two files inside this book have the same name, so it was left alone.')
        new, gone, done = {}, set(), []
        if tags:
            found = audit.calibre_tags(book)
            raw = book.read(book.opf_name)
            fixed = without_tags(raw, book.opf.get('unique-identifier'))
            if fixed != raw:
                new[book.opf_name] = fixed
            gone = {audit.BOOKMARKS} & set(book.names)
            done.append(f"Removed {audit.count(len(found), 'calibre leftover')}: {audit.listed(found, 9)}.")
        if pictures:
            for name in book.names:
                if re.search(r'\.jpe?g$', name, re.I):
                    raw = book.read(name)
                    seen = audit.look_at_picture(raw)
                    if seen and seen[2] == 'CMYK' and seen[3]:
                        new[name] = to_srgb(raw)
                        done.append(f'Converted {audit.base(name)} from CMYK to sRGB.')
        now = time.localtime()[:6]
        with zipfile.ZipFile(dest, 'w') as z:
            z.comment = book.zip.comment
            for i in book.zip.infolist():
                if i.filename in gone:
                    continue
                n = zipfile.ZipInfo(i.filename, now if i.filename in new else i.date_time)
                n.compress_type, n.external_attr, n.create_system = i.compress_type, i.external_attr, i.create_system
                z.writestr(n, new[i.filename] if i.filename in new else book.zip.read(i))
        check_copy(book, dest, new, gone)
    return done


def check_copy(book, dest, new, gone):
    ' Make sure that only the fixes differ, and that they worked '
    with zipfile.ZipFile(dest) as z:
        same = [i.filename for i in book.zip.infolist() if i.filename not in gone] == z.namelist()
        same = same and all(z.read(n) == (new[n] if n in new else book.zip.read(n)) for n in z.namelist())
        for name, raw in new.items():
            if name != book.opf_name:
                old, now = audit.look_at_picture(book.read(name)), audit.look_at_picture(z.read(name))
                same = same and now and now[2] == 'RGB' and sorted(now[:2]) == sorted(old[:2])
    if not same:
        raise FixError("The fixed copy didn't match the original, so nothing was saved.")
