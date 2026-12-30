__license__ = 'GPL v3'
__copyright__ = '2026, Smiggle2406'

# Reads one EPUB and works out whether it's still the file the publisher made. Nothing in here changes the book, and
# nothing needs calibre's window or the internet.

import collections
import datetime
import hashlib
import html
import io
import plistlib
import posixpath
import re
import struct
import unicodedata
import zipfile
import zlib
from urllib.parse import unquote

from lxml import etree
from PIL import Image

OPF = '{http://www.idpf.org/2007/opf}'
DC = '{http://purl.org/dc/elements/1.1/}'
APPLE_FILE = 'iTunesMetadata.plist'
BOOKMARKS = 'META-INF/calibre_bookmarks.txt'
# Files that only exist in books locked with DRM
LOCK_FILES = {'META-INF/rights.xml', 'META-INF/sinf.xml', 'META-INF/license.lcpl'}
# Details that only Apple puts in, for the books it sells
RECEIPT_KEYS = {'purchaseDate', 'appleId', 'userName', 'accountInfo', 'com.apple.iTunesStore.downloadInfo'}
FONT_SCRAMBLERS = {'http://www.idpf.org/2008/embedding': 1040, 'http://ns.adobe.com/pdf/enc#RC': 1024}
FONT_STARTS = (b'OTTO', b'\0\1\0\0', b'true', b'ttcf', b'wOFF', b'wOF2')
# EPUB 2 has nowhere to put a series, so these two calibre tags are the usual way to store one and count as useful
SERIES_TAGS = {'calibre:series', 'calibre:series_index'}
MIN_COVER_WIDTH = 1000

TAG = re.compile(r'''<(/?)([A-Za-z][\w:.-]*)((?:[^<>"']|"[^"]*"|'[^']*')*)>''')
ATTR = re.compile(r'''([\w:.-]+)\s*=\s*(?:"([^"]*)"|'([^']*)')''')
CSS_URL = re.compile(r'''url\(\s*(?:"([^"]*)"|'([^']*)'|([^)"']*))\s*\)|@import\s+(?:"([^"]*)"|'([^']*)')''', re.I)
HTML_TAGS = frozenset('''html head title base link meta style body article section nav aside h1 h2 h3 h4 h5 h6 hgroup header
footer address p hr pre blockquote ol ul menu li dl dt dd figure figcaption main search div a em strong small s cite q dfn abbr
ruby rt rp rb rtc data time code var samp kbd sub sup i b u mark bdi bdo span br wbr ins del picture source img iframe embed
object param video audio track map area table caption colgroup col tbody thead tfoot tr td th form label input button select
datalist optgroup option textarea output progress meter fieldset legend details summary dialog script noscript template slot
canvas svg math acronym applet basefont big center dir font frame frameset isindex noframes strike tt nobr'''.split())

# Programs that turn other files into EPUBs, looked for where a file says what made it
CONVERTERS = (
    (r'abbyy|finereader|omnipage|readiris|tesseract', 'scan'),
    (r'pandoc|writer2epub|bookdesigner|fb2|epubor|aspose|pdf', 'converter'),
    (r'microsoft word|libreoffice|openoffice|google docs|atlantis', 'document'),
)


class NotABook(Exception):
    pass


class Report:

    ' What the window shows. Each line is (level, text), and the levels are ok, note, warn, bad and apple '

    def __init__(self, verdict, summary):
        self.verdict, self.summary = verdict, summary
        self.sure = True            # False when a book looks original, but nothing shows who made it
        self.details_only = False   # True when a book was edited, but its pages look untouched
        self.apple = None           # (series, place in it) when Apple's series numbers were added
        self.sections = []
        self.details = {}
        self.cover = None
        self.tags = []      # what "Remove calibre's tags" would take out
        self.cmyk = []      # pictures in print colours: (name, has a colour profile)

    def add(self, title, lines):
        self.sections.append((title, lines))

    @property
    def problems(self):
        ' Things to look at, apart from the marks that already decided the verdict '
        return [text for title, lines in self.sections if title != 'Marks inside' for level, text in lines if level in ('warn', 'bad')]


Cover = collections.namedtuple('Cover', 'name width height colours profile declared')
Item = collections.namedtuple('Item', 'id href name media properties fallback')
Entry = collections.namedtuple('Entry', 'label page anchor depth')


# Small helpers {{{
def nfc(text):
    return unicodedata.normalize('NFC', text)


def clean(text):
    return re.sub(r'\s+', ' ', text or '').strip()


def count(n, one, many=None):
    return f'{n:,} {one if n == 1 else many or one + "s"}'


def listed(names, limit=3):
    ' "a, b, c and 4 more" '
    names = list(dict.fromkeys(names))
    if len(names) <= limit:
        return ', '.join(names[:-1]) + ' and ' + names[-1] if len(names) > 1 else ''.join(names)
    return f'{", ".join(names[:limit])} and {len(names) - limit:,} more'


def base(name):
    return posixpath.basename(name)


def parse(raw):
    return etree.fromstring(raw, parser=etree.XMLParser(recover=True, resolve_entities=False, no_network=True, huge_tree=True))


def is_isbn(text):
    n = re.sub(r'[\s-]|^urn:isbn:|^isbn:?', '', (text or '').strip().lower())
    return n if re.fullmatch(r'97[89]\d{10}', n) and sum(int(d) * (3 if i % 2 else 1) for i, d in enumerate(n)) % 10 == 0 else None


def day(d):
    return f'{d.day} {d:%B %Y}'


def what_is_it(path):
    ' Why a file called .epub does not open as one '
    with open(path, 'rb') as f:
        start = f.read(80)
    if not start:
        return "The file is empty, so it may still be downloading, or the download failed."
    for test, name in ((start[:4] == b'%PDF', 'a PDF'), (start[60:68] in (b'BOOKMOBI', b'TEXtREAd'), 'a Kindle book'), (start[:4] == b'Rar!', 'a RAR archive'),
                       (start[:4] == b'7z\xbc\xaf', 'a 7-Zip archive')):
        if test:
            return f'This is {name} with .epub on the end of its name.'
    if re.match(rb'\s*<(?:!doctype|html)', start, re.I):
        return "This is a web page, not a book, so the download didn't work."
    if start[:2] == b'PK':
        return "The file is damaged or didn't finish downloading."
    return "This isn't an EPUB."
# }}}


class Book:

    ' An EPUB opened for reading '

    def __init__(self, path):
        try:
            self.zip = zipfile.ZipFile(path)
        except zipfile.BadZipFile:
            raise NotABook(what_is_it(path)) from None
        self.info = [i for i in self.zip.infolist() if not i.is_dir()]
        self.names = [i.filename for i in self.info]
        self.have = {nfc(n): n for n in self.names}
        self.lower = {n.lower(): name for n, name in self.have.items()}
        self.damaged, self.kept = [], {}

        opf = ''
        if 'META-INF/container.xml' in self.names:
            root = parse(self.read('META-INF/container.xml'))
            opf = '' if root is None else root.xpath('string(//*[local-name()="rootfile"]/@full-path)')
        self.opf_name = self.find(opf) or next((n for n in self.names if n.lower().endswith('.opf')), None)
        if not self.opf_name:
            if any(n.lower().endswith('.epub') for n in self.names):
                raise NotABook('This is a zip file with an EPUB inside it. Unzip it first.')
            raise NotABook("This isn't a working EPUB. The file that lists its contents is missing.")
        self.locked = bool(LOCK_FILES & set(self.names))
        self.fonts_scrambled = {}
        self.read_encryption()
        self.opf = parse(self.read(self.opf_name))
        if self.opf is None:
            raise NotABook(f"This EPUB won't open. Its contents file, {base(self.opf_name)}, can't be read.")
        self.items = {}
        for i in self.opf.iter('{*}item'):
            href = (i.get('href') or '').strip()
            self.items[i.get('id')] = Item(i.get('id'), href, self.resolve(self.opf_name, href), (i.get('media-type') or '').lower(), (i.get('properties') or '').split(), i.get('fallback'))
        media = {i.name: i.media for i in self.items.values()}
        self.pages = [n for n in self.names if re.search(r'\.x?html?$', n, re.I) or media.get(n) == 'application/xhtml+xml']
        self.styles = [n for n in self.names if n.lower().endswith('.css') or media.get(n) == 'text/css']
        self.spine = [self.items.get(r.get('idref')) for r in self.opf.iter('{*}itemref')]
        self.uid = next((clean(''.join(e.itertext())) for e in self.opf.iter('{*}identifier') if e.get('id') and e.get('id') == self.opf.get('unique-identifier')), '')

    # Reading {{{
    def read(self, name):
        if name not in self.kept:
            try:
                raw = self.zip.read(name)
            except (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError, NotImplementedError, OSError):
                self.damaged.append(name)
                raw = b''
            if len(raw) > 1 << 20:
                return raw
            self.kept[name] = raw
        return self.kept[name]

    def text(self, name):
        raw = self.read(name)
        if raw[:2] in (b'\xff\xfe', b'\xfe\xff'):
            return raw.decode('utf-16', 'replace')
        said = re.match(rb'\s*<\?xml[^>]*encoding=["\']([\w.-]+)', raw[:200])
        try:
            return raw.decode(said.group(1).decode('ascii') if said else 'utf-8-sig')
        except (LookupError, UnicodeDecodeError):
            return raw.decode('utf-8', 'replace')

    def find(self, name):
        ' The real name of a file inside the book, whichever way its accents were typed '
        return self.have.get(nfc(name or ''))

    def resolve(self, page, href):
        ' Which file a link on this page points to, whether or not it exists '
        path = html.unescape(href).split('#')[0].strip()
        for p in (unquote(path).split('?')[0], unquote(path), path):
            full = p.lstrip('/') if p.startswith('/') else posixpath.normpath(posixpath.join(posixpath.dirname(page), p)) if p else page
            if self.find(full):
                return self.find(full)
        return posixpath.normpath(posixpath.join(posixpath.dirname(page), unquote(path)))

    def read_encryption(self):
        if 'META-INF/encryption.xml' not in self.names:
            return
        root = parse(self.read('META-INF/encryption.xml'))
        for d in () if root is None else root.xpath('//*[local-name()="EncryptedData"]'):
            how = d.xpath('string(*[local-name()="EncryptionMethod"]/@Algorithm)')
            what = unquote(d.xpath('string(.//*[local-name()="CipherReference"]/@URI)')).lstrip('/')
            if how in FONT_SCRAMBLERS:
                self.fonts_scrambled[self.find(what) or what] = how
            else:
                self.locked = True
    # }}}

    def words(self, page, links=True):
        ' How many words are on a page, with or without the ones that are links '
        body = re.sub(r'<(head|style|script%s)\b[^>]*(?<!/)>.*?</\1>|<!--.*?-->' % ('' if links else '|a'), ' ', self.text(page), flags=re.S | re.I)
        return len(re.sub(r'<[^>]+>|&#?\w+;', ' ', body).split())

    def dc(self, name):
        return [clean(''.join(e.itertext())) for e in self.opf.iter('{*}' + name) if clean(''.join(e.itertext()))]

    def metas(self):
        ' Every <meta> in the contents file, as (name or property, value, element) '
        for m in self.opf.iter('{*}meta'):
            yield (m.get('name') or m.get('property') or '').strip(), clean(m.get('content') or ''.join(m.itertext())), m

    def contents(self):
        ' The contents list, in order '
        nav = next((i.name for i in self.items.values() if 'nav' in i.properties and self.find(i.name)), None)
        ncx = next((i.name for i in self.items.values() if i.media == 'application/x-dtbncx+xml' and self.find(i.name)),
                   next((n for n in self.names if n.lower().endswith('.ncx')), None))
        ans = []
        if nav:
            root = parse(self.read(nav))
            lists = [] if root is None else root.xpath('//*[local-name()="nav"][@*[local-name()="type"]="toc"]') or root.xpath('(//*[local-name()="nav"])[1]')
            for a in lists[0].xpath('.//*[local-name()="a"][@href]') if lists else ():
                ans.append(self.entry(nav, clean(''.join(a.itertext())), a.get('href'), int(a.xpath('count(ancestor::*[local-name()="ol"])'))))
        if not ans and ncx:
            root = parse(self.read(ncx))
            for p in () if root is None else root.xpath('//*[local-name()="navMap"]//*[local-name()="navPoint"]'):
                ans.append(self.entry(ncx, clean(p.xpath('string(*[local-name()="navLabel"])')), p.xpath('string(*[local-name()="content"]/@src)'),
                                      int(p.xpath('count(ancestor::*[local-name()="navPoint"])'))))
        return ans

    def entry(self, page, label, href, depth):
        return Entry(label, self.resolve(page, href), unquote(href.partition('#')[2]), depth)


class Pages:

    ' One pass over every tag in the book, noting what the checks below need '

    def __init__(self, book):
        self.classes, self.odd = collections.Counter(), collections.Counter()
        self.on = collections.defaultdict(set)      # kind of mark: the pages it's on
        self.ids, self.links = {}, []               # links are (page, tag, address)
        self.example = {}
        self.made_by = []
        for page in book.pages:
            self.read(book, page)

    def mark(self, kind, page, example=None):
        self.on[kind].add(page)
        if example:
            self.example.setdefault(kind, example)

    def read(self, book, page):
        text = book.text(page)
        if re.match(r'\s*<!--\s*\?xml', text):
            self.mark('web', page)
        for c in re.findall(r'<!--(.*?)-->', text, re.S):
            if 'kobo-style' in c:
                self.mark('kobo', page)
        text = re.sub(r'<!--.*?-->|<!\[CDATA\[.*?\]\]>', ' ', text, flags=re.S)
        for css in re.findall(r'<style\b[^>]*>(.*?)</style>', text, re.S | re.I):
            self.links += [(page, 'style', u) for u in css_links(css)]
        text = re.sub(r'(<(script|style)\b[^>]*(?<!/)>).*?</\2>', r'\1', text, flags=re.S | re.I)
        ids, drawing = set(), 0
        for close, name, attrs in TAG.findall(text):
            name = name.lower()
            if name.rpartition(':')[2] in ('svg', 'math'):
                drawing += -1 if close else 0 if attrs.rstrip().endswith('/') else 1
            if close:
                continue
            short = name.partition(':')[2] if name.startswith(('xhtml:', 'html:', 'h:')) else name
            if not drawing and short not in HTML_TAGS and not name.startswith(('epub:', 'ops:', 'svg:', 'm:', 'mml:', 'math:')):
                self.odd[name] += 1
                self.mark('mbp' if name.startswith('mbp:') else 'word' if name.startswith(('o:', 'st1:', 'w:', 'v:')) else 'odd', page)
            if not attrs or '=' not in attrs:
                continue
            a = {k.lower(): v1 or v2 for k, v1, v2 in ATTR.findall(attrs)}
            for key in ('id', 'xml:id') + (('name',) if short == 'a' else ()):
                if a.get(key):
                    ids.add(html.unescape(a[key]))
                    self.look_at_id(a[key], page)
            for c in a.get('class', '').split():
                self.classes[c] += 1
                self.look_at_class(c, page)
            if short == 'meta':
                self.look_at_meta(a, page)
            elif 'aid' in a and re.fullmatch(r'[0-9A-Z]{1,8}', a['aid']) or 'data-amznremoved' in a or 'data-amznpagebreak' in a:
                self.mark('kindle', page)
            for key in ('src', 'poster', 'href', 'xlink:href') + (('data',) if short == 'object' else ()):
                if a.get(key) and not (key == 'href' and short == 'base'):
                    self.links.append((page, short.rpartition(':')[2], a[key]))
            if 'url(' in a.get('style', ''):
                self.links += [(page, 'style', u) for u in css_links(html.unescape(a['style']))]
        self.ids[page] = ids

    def look_at_id(self, value, page):
        if value.startswith('filepos'):
            self.mark('filepos', page)
        elif value.startswith(('GBS.', 'gbs.')):
            self.mark('google', page)
        elif value.startswith('kobo.'):
            self.mark('kobo', page)
        elif value.startswith('sigil_'):
            self.mark('sigil', page)
        elif value.startswith('calibre_pb_'):
            self.mark('calibre', page)
        elif value == 'calibre_generated_inline_toc':
            self.mark('calibre toc', page)

    def look_at_class(self, value, page):
        if re.fullmatch(r'p?calibre_?\d*', value):
            self.mark('calibre', page, value if re.search(r'\d', value) else None)
        elif re.fullmatch(r'mbp_?pagebreak', value):
            self.mark('mbp', page)
        elif re.fullmatch(r'sgc[-_]\w+|sigil_\w+', value):
            self.mark('sigil', page)
        elif value.startswith('Mso'):
            self.mark('word', page)
        elif re.fullmatch(r'class_s[0-9A-Z]{1,5}(-\d+)?', value):
            self.mark('kfx', page)
        elif value.lower() == 'kobospan':
            self.mark('kobo', page)

    def look_at_meta(self, a, page):
        name, value = a.get('name', '').lower(), html.unescape(a.get('content', ''))
        if name.startswith('adept.'):
            self.mark('adobe', page)
        elif name == 'calibre:cover':
            self.mark('calibre cover', page)
        elif name == 'calibre-content' and value == 'jacket':
            self.mark('calibre jacket', page)
        elif name == 'generator' and value:
            self.made_by.append(value)


def css_links(css):
    css = re.sub(r'/\*.*?\*/', ' ', css, flags=re.S)
    return [u.strip() for u in (next((g for g in m if g), '') for m in CSS_URL.findall(css)) if u.strip()]


# Marks {{{
def leftover(kind, attrs, text, main_id):
    ' A short name for something calibre left in the contents file, or None for anything else. The attributes have no prefixes '
    name = (attrs.get('name') or attrs.get('property') or '').strip()
    if kind == 'meta' and name.startswith('calibre:') and name not in SERIES_TAGS:
        return name[8:].replace('user_metadata:#', 'column ').replace('_', ' ')
    if kind == 'identifier' and not (main_id and attrs.get('id') == main_id) and (attrs.get('scheme', '').lower() == 'calibre' or text.lower().startswith('calibre:')):
        return 'calibre ID'
    if kind == 'contributor' and re.match(r'calibre \(', text):
        return '"made by calibre" note'


def calibre_tags(book):
    ' Everything that calibre left in the contents file, and its viewer\'s bookmarks '
    ans = []
    for kind in ('meta', 'identifier', 'contributor'):
        for el in book.opf.iter('{*}' + kind):
            attrs = {k.rpartition('}')[2]: v for k, v in el.attrib.items()}
            what = leftover(kind, attrs, clean(''.join(el.itertext())), book.opf.get('unique-identifier'))
            if what:
                ans.append(what)
    if any('calibre:title-page' in i.properties for i in book.items.values()):
        ans.append('cover page label')
    if re.search(r'\bcalibre:\s*\S', book.opf.get('prefix') or ''):
        ans.append('prefix')
    if BOOKMARKS in book.names:
        ans.append('reading places')
    return ans


def apple_file(book):
    ' What Apple\'s file inside the book says, if it has one '
    try:
        keys = plistlib.loads(book.read(APPLE_FILE)) if APPLE_FILE in book.names else {}
    except Exception:
        keys = {}
    return keys if isinstance(keys, dict) else {}


def apple_series(book):
    ' (series, place in it) if someone added Apple\'s series numbers. Books that Apple sold have them already, so those don\'t count '
    keys = apple_file(book)
    if keys.get('seriesAdamId') and not RECEIPT_KEYS & set(keys):
        return clean(str(keys.get('seriesTitle') or '')), clean(str(keys.get('seriesSequenceNumber') or ''))


def in_apple_books(apple):
    ' "as book 1 of Heroes of Olympus" '
    series, place = apple
    return f' as book {place} of {series}' if series and place else f' with {series}' if series else ''


def find_marks(book, pages):
    ' Everything that shows how the file was made or changed, as lists of lines for each kind '
    converted, edited, touched, shop, notes, why = [], [], [], [], [], set()
    on, total = pages.on, len(book.pages)

    def where(kind):
        n = len(on[kind])
        return f'on {n:,} of {count(total, "page")}' if n < total else 'on every page' if total > 1 else 'on its only page'

    in_css = next((n for n in book.styles if re.search(r'\.p?calibre_?\d*\b[^{};]*\{', book.text(n))), None)
    if on['calibre'] or in_css:
        example = pages.example.get('calibre', 'calibre')
        spot = where('calibre') if on['calibre'] else f'in {base(in_css)}'
        converted.append(f"Calibre's converter built the pages. It leaves style names like {example}, and they're {spot}.")
        why.add('calibre')
    kindle = []
    if on['filepos'] or any('filepos' in a.partition('#')[2] for _, tag, a in pages.links if tag == 'a'):
        kindle.append(f'Kindle position links ({where("filepos")})' if on['filepos'] else 'Kindle position links')
    if on['mbp']:
        kindle.append(f'Kindle page breaks, mbp:pagebreak ({where("mbp")})')
    if on['kindle'] or any(a.startswith('kindle:') for _, _, a in pages.links):
        kindle.append("Amazon's own codes" + (f' ({where("kindle")})' if on['kindle'] else ''))
    if re.search(r'BEGIN INFORMATION ONLY|MetaData (?:converted )?from (?:RESC|EXTH)|name="(?:Cover ThumbNail Image|Creator-Software|fontsignature)"', book.text(book.opf_name)):
        kindle.append(f'notes from KindleUnpack in {base(book.opf_name)}')
    elif {'part', 'styl'} <= {base(n)[:4] for n in book.names if re.search(r'(?:^|/)(?:Text/part\d{4}\.xhtml|Styles/style\d{4}\.css)$', n)}:
        kindle.append('the file names KindleUnpack uses')
    if any(re.search(r'(?:^|/)image_rsrc\w+\.\w+$', n) for n in book.names) or sum(n for c, n in pages.classes.items() if c.startswith('class_s')) > 20 and on['kfx']:
        kindle.append("the names Amazon's KFX format uses")
    if kindle:
        converted.append(f'It was made from a Kindle book. It has {listed(kindle, 9)}.')
        why.add('kindle')
    if len(on['web']) > max(2, total / 2):
        converted.append(f'The pages were saved again by a program that treats them as web pages. It broke the first line {where("web")}.')
        why.add('rebuilt')
    odd = collections.Counter({t: n for t, n in pages.odd.items() if not t.startswith(('mbp:', 'o:', 'st1:', 'w:', 'v:'))})
    if sum(odd.values()) >= 20 or len(on['odd']) > max(2, total / 5):
        tags = listed([f'<{t}>' for t, _ in odd.most_common(3)])
        converted.append(f"It uses tags that don't exist in ebooks: {tags}, {count(sum(odd.values()), 'time')} {where('odd')}. Publishers' software doesn't do that.")
        why.add('rebuilt')

    tools = [v for n, v, _ in book.metas() if n.lower() in ('generator', 'software') and re.search('[A-Za-z]', v)] + pages.made_by
    tools = list(dict.fromkeys(tools))
    for tool in list(tools):
        kind = next((k for pattern, k in CONVERTERS if re.search(pattern, tool, re.I)), None)
        if kind and kind not in why:
            converted.append({'scan': f'It was made from a scan with {tool[:60]}.', 'converter': f'It was made with {tool[:60]}, which converts other files into ebooks.',
                              'document': f'It was made from a document, with {tool[:60]}. Some self-published books are made this way.'}[kind])
            why.add(kind)
        if kind:
            tools.remove(tool)
    if 'document' not in why and (len(on['word']) > max(2, total / 5) or any(re.search(r'\bmso-[\w-]+\s*:', book.text(n)) for n in book.styles)):
        converted.append('It was made from a Microsoft Word document' + (f' (Word styles {where("word")})' if on['word'] else '') + '. Some self-published books are made this way.')
        why.add('document')

    # Kobo adds its code to every page, so when only a few have it, someone took it out of the others
    kobo_removed = 0 < len(on['kobo']) < total / 2
    if kobo_removed:
        edited.append(f"Kobo's own code was taken out of the pages, so they were saved again. Kobo puts it on every page of the books it sells, but here it's only {where('kobo')}.")
        why.add('kobo')
    sigil = next((v for n, v, _ in book.metas() if n.lower() == 'sigil version'), None)
    if sigil or on['sigil']:
        edited.append(f"It was saved in Sigil{' ' + sigil if sigil else ''}, an EPUB editor. Some publishers use it too, so this alone doesn't prove a change.")
    if on['calibre jacket']:
        edited.append(f'Calibre added a page about the book ({listed(map(base, sorted(on["calibre jacket"])))}).')
    if on['calibre toc']:
        edited.append(f'Calibre added a contents page ({listed(map(base, sorted(on["calibre toc"])))}).')
    if on['calibre cover']:
        touched.append(f'Calibre added its own cover page ({listed(map(base, sorted(on["calibre cover"])))}).')
    ncx = next((n for n in book.names if n.lower().endswith('.ncx')), None)
    if ncx and re.search(r'<[^>]*dtb:generator[^>]*calibre \(|<[^>]*calibre \([^>]*dtb:generator', book.text(ncx)):
        touched.append('Calibre rebuilt the contents list.')
    tags = [t for t in calibre_tags(book) if t != 'reading places']
    if tags:
        touched.append(f"Calibre changed the book's details. It left {count(len(tags), 'tag')} in {base(book.opf_name)}: {listed(tags, 6)}.")
    changed, made = dates_disagree(book)
    if changed:
        touched.append(f"The dates don't add up. {base(book.opf_name)} says it was changed on {day(changed)}, but the file itself is from {day(made)}, so the details were changed later.")
    if any(n in SERIES_TAGS for n, _, _ in book.metas()):
        touched.append("The series was added with calibre's tags. EPUB 2 has no other place for it, so it's worth keeping." if not (book.opf.get('version') or '').startswith('3')
                       else "The series was added with calibre's tags.")
    if BOOKMARKS in book.names:
        notes.append("Calibre's viewer saved someone's reading place in it. That doesn't change the book.")

    if RECEIPT_KEYS & set(apple_file(book)):
        shop.append("It came from Apple's store.")
    if on['adobe']:
        shop.append(f"It came from a shop that uses Adobe's system, which left a tag {where('adobe')}. That's normal.")
    if on['kobo'] and not kobo_removed:
        shop.append(f"It has Kobo's own code {where('kobo')}. Kobo adds that to the books it sells.")
    if on['google']:
        shop.append(f"It has Google's page markers {where('google')}. Google adds those to the books it sells.")
    if any(n == 'BNContentKind' for n, _, _ in book.metas()):
        shop.append('It came from Barnes & Noble.')
    tools = [t for t in tools if not re.match('calibre', t, re.I)]
    if tools:
        notes.insert(0, f'It was made with {listed([t[:60] for t in tools], 2)}.')
    return converted, edited, touched, shop, notes, why, bool(tools)


def file_dates(book):
    ' The date on each file inside the book, leaving out the ones that are missing or only filled in with 1980 '
    ans = {}
    for i in book.info:
        try:
            ans[i.filename] = datetime.date(*i.date_time[:3])
        except ValueError:
            pass
    return {n: d for n, d in ans.items() if d.year > 1990}


def dates_disagree(book):
    ' (when the contents file says it was changed, the date on that file) if it says it was changed long after it was made '
    made = file_dates(book).get(book.opf_name)
    for name, value, _ in book.metas():
        m = re.match(r'(\d{4})-(\d\d)-(\d\d)', value) if name == 'dcterms:modified' else None
        if m and made:
            try:
                changed = datetime.date(*map(int, m.groups()))
            except ValueError:
                continue
            # Some publishers use the day the book comes out, which can be a few months after they make the file
            if changed - made > datetime.timedelta(days=180):
                return changed, made
    return None, None


def later_pages(book):
    ' Pages that were saved long after most of the others: (their names, that later date, the usual date) '
    dates = file_dates(book)
    ours = [p for p in book.pages if p in dates]
    if len(ours) < 5:
        return [], None, None
    usual = collections.Counter(dates[p] for p in ours).most_common(1)[0][0]
    late = [p for p in ours if dates[p] - usual > datetime.timedelta(days=30)]
    # Changing the cover or the contents list also saves the contents page again, so that one doesn't count
    late = [p for p in late if book.words(p, links=False) > 40]
    return late, max((dates[p] for p in late), default=None), usual
# }}}


# Reading order {{{
def _number_words():
    ones = 'one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen'.split()
    tens = 'twenty thirty forty fifty sixty seventy eighty ninety'.split()
    ans = {w: n for n, w in enumerate(ones, 1)}
    for t, word in enumerate(tens, 2):
        ans[word] = t * 10
        ans.update({f'{word} {w}': t * 10 + n for n, w in enumerate(ones[:9], 1)})
    ans['one hundred'] = 100
    return ans


NUMBER_WORDS = _number_words()


def chapter_number(label):
    ' (how it is written, number) for labels like "Chapter 4", "4. The Hike", "IV" and "Twenty-One" '
    t = clean(label)
    m = re.match(r'chapter\s+(.+)', t, re.I)
    kind, rest = ('chapter', m.group(1)) if m else ('bare', t)
    m = re.match(r'(\d{1,3})(?![\d,]|\.\d|st\b|nd\b|rd\b|th\b)(.?)', rest)
    if m:
        return kind + ' digits', int(m.group(1))
    m = re.match(r'([IVXLC]+)(?=$|[.:]|\s*[\u2013\u2014-]\s' + (r'|\s' if kind == 'chapter' else '') + ')', rest)
    if m:
        values, n, last = dict(I=1, V=5, X=10, L=50, C=100), 0, 0
        for c in reversed(m.group(1)):
            n, last = n + (values[c] if values[c] >= last else -values[c]), max(last, values[c])
        return kind + ' roman', n
    words = re.split(r'[\s-]+', re.split(r'[.:\u2013\u2014]', rest.lower())[0].strip())
    for size in (2, 1):
        n = NUMBER_WORDS.get(' '.join(words[:size]))
        if n and (kind == 'chapter' or len(words) == size):
            return kind + ' words', n


def missing_chapters(entries):
    ' Gaps and jumps in the chapter numbers of the contents list, or nothing when the numbers are not a clear run '
    runs = collections.defaultdict(list)
    for at, e in enumerate(entries):
        found = chapter_number(e.label)
        if found:
            runs[e.depth, found[0]].append((found[1], e.label, at))
    ans = []
    for (depth, _), run in runs.items():
        odd = []
        for (a, before, here), (b, label, there) in zip(run, run[1:]):
            # A heading in between could be the reason for a jump, so only neighbours count
            if b in (a, a + 1) or b == 1 or any(e.depth <= depth for e in entries[here + 1:there]):
                continue
            if b > a:
                gone = [str(n) for n in range(a + 1, b)]
                odd.append(f'The contents list goes from "{before[:40]}" to "{label[:40]}", so chapter{"" if len(gone) == 1 else "s"} {listed(gone, 4)} may be missing.')
            else:
                odd.append(f'In the contents list, "{label[:40]}" comes after "{before[:40]}".')
        # With more jumps than that, they probably aren't chapter numbers at all
        if len(run) >= 5 and len(odd) <= max(1, len(run) // 8):
            ans += odd
    return ans


def check_order(book):
    lines, entries = [], book.contents()
    spine = [i.name for i in book.spine if i and book.find(i.name)]
    lost = len(book.spine) - len(spine)
    if not spine:
        return [('bad', 'The book has no reading order, so most readers will show nothing.')]
    if lost:
        lines.append(('bad', f'{count(lost, "page")} in the reading order {"is" if lost == 1 else "are"} missing from the file.'))
    twice = [n for n, c in collections.Counter(spine).items() if c > 1]
    if twice:
        lines.append(('warn', f'{listed(map(base, twice))} {"is" if len(twice) == 1 else "are"} in the reading order twice.'))
    spare = {i.name for i in book.items.values() if 'nav' in i.properties} | {book.items[i.fallback].name for i in book.items.values() if i.fallback in book.items}
    left_out = [p for p in book.pages if p not in spine and p not in spare and book.words(p) > 100]
    if left_out:
        lines.append(('bad' if len(left_out) > 5 else 'warn', f'{count(len(left_out), "page")} of text {"isn" if len(left_out) == 1 else "aren"}\'t in the reading order, so readers skip '
                             f'{"it" if len(left_out) == 1 else "them"}: {listed(map(base, sorted(left_out)))}.'))

    wrong = [e.label or base(e.page) for e in entries if not book.find(e.page)]
    if wrong:
        lines.append(('bad', f'{count(len(wrong), "entry", "entries")} in the contents list {"goes" if len(wrong) == 1 else "go"} nowhere: {listed([w[:40] for w in wrong])}.'))
    place = {p: n for n, p in reversed(list(enumerate(spine)))}
    known = [(place[e.page], e.label) for e in entries if e.page in place]
    back = [(b, a) for a, b in zip(known, known[1:]) if b[0] < a[0]]
    if back:
        b, a = back[0]
        more = f' There {"is 1 more jump" if len(back) == 2 else f"are {len(back) - 1} more jumps"} like it.' if len(back) > 1 else ''
        lines.append(('warn', f'The contents list and the reading order disagree. "{b[1][:40]}" is listed after "{a[1][:40]}", but it comes first in the book.{more}'))
    lines += [('warn', text) for text in missing_chapters(entries)]

    # Pages called chapter1, chapter10, chapter2 were put in order by a computer that sorts by letters
    groups = collections.defaultdict(list)
    for p in spine:
        m = re.fullmatch(r'(.*?)(\d+)(\D*)', p)
        if m:
            groups[m.group(1), m.group(3)].append((int(m.group(2)), p))
    for group in groups.values():
        jumps = [(a, b) for a, b in zip(group, group[1:]) if b[0] < a[0]]
        if len(group) > 9 and jumps and [p for _, p in group] == sorted(p for _, p in group):
            lines.append(('bad', f'The pages are sorted like words, not numbers, so {base(jumps[0][1][1])} comes after {base(jumps[0][0][1])}.'))
            break
    if not entries:
        lines.append(('warn', 'There is no contents list.'))
    if not any(level in ('warn', 'bad') for level, _ in lines):
        lines.append(('ok', f'{count(len(spine), "page")} in order, and the contents list ({count(len(entries), "entry", "entries")}) follows the same order.'))
    return lines
# }}}


# Links, pictures and fonts {{{
def check_links(book, pages):
    lines = []
    if book.damaged:
        lines.append(('bad', f'{count(len(book.damaged), "file")} inside can\'t be read, so the download may be damaged: {listed(map(base, book.damaged))}.'))
    links = list(pages.links)
    for n in book.styles:
        links += [(n, 'style', u) for u in css_links(book.text(n))]
    missing, seen, dead, good = collections.defaultdict(lambda: collections.defaultdict(set)), collections.defaultdict(set), [], 0
    for page, tag, address in links:
        address = html.unescape(address).strip()
        if re.match(r'[a-z][a-z0-9+.-]+:', address, re.I) and not address.lower().startswith('file:'):
            continue
        target = book.resolve(page, address)
        kind = ('link' if tag in ('a', 'area') else 'style sheet' if tag == 'link' or tag == 'style' and target.lower().endswith('.css') else 'script' if tag == 'script'
                else 'font' if re.search(r'\.(otf|ttf|woff2?|ttc)$', target, re.I) else 'picture' if tag in ('img', 'image', 'style', 'input', 'video', 'object', 'embed') else 'file')
        if kind == 'link':
            anchor = html.unescape(unquote(address.partition('#')[2]))
            if not book.find(target) or anchor and not re.search(r'[=(]', anchor) and target in pages.ids and anchor not in pages.ids[target]:
                dead.append(f'{base(page)} to {address[-50:]}')
            else:
                good += 1
        elif book.find(target):
            seen[kind].add(target)
        else:
            missing[kind][target].add(page)
    used = {t for kind in missing.values() for t in kind}
    listed_only = [i.name for i in book.items.values() if i.href and not book.find(i.name) and i.name not in used and not re.match(r'\w+://', i.href)]
    for kind, level, effect in (('picture', 'bad', ''), ('style sheet', 'bad', ' That formatting is lost.'), ('font', 'note', ' Readers use a plain font instead.'),
                                ('script', 'note', " Books don't need scripts, so this doesn't matter."), ('file', 'warn', '')):
        gone = missing.get(kind)
        if not gone:
            continue
        capitals = [t for t in gone if nfc(t).lower() in book.lower]
        what = listed([f'{base(t)} (used in {listed(map(base, sorted(p)), 1)})' for t, p in sorted(gone.items())], 2)
        text = f'{count(len(gone), kind)} {"isn" if len(gone) == 1 else "aren"}\'t in the book: {what}.{effect}'
        if capitals:
            text += f" {base(capitals[0])} is there under a name with different capitals, and many readers won't find it."
        lines.append((level, text))
    if listed_only:
        lines.append(('warn', f'{count(len(listed_only), "file")} listed in {base(book.opf_name)} {"isn" if len(listed_only) == 1 else "aren"}\'t in the book: {listed(map(base, listed_only))}.'))
    if dead:
        lines.append(('warn', f'{count(len(dead), "link")} inside the book {"goes" if len(dead) == 1 else "go"} nowhere: {listed(dead, 2)}.'))
    if not any(level in ('warn', 'bad') for level, _ in lines):
        parts = [count(len(seen[k]), k) for k in ('picture', 'style sheet') if seen[k]] + ([count(good, 'link')] if good else [])
        works = 'and it works' if sum(len(seen[k]) for k in ('picture', 'style sheet')) + good == 1 else 'all working'
        lines.insert(0, ('ok', f'{listed(parts, 9)}, {works}.' if parts else 'There are no pictures or links to go wrong.'))
    return lines


def unscrambled(raw, how, ident):
    ' The first four bytes of a font once the scrambling is undone with this ID '
    if how.startswith('http://www.idpf.org'):
        key = hashlib.sha1(re.sub(r'[\x20\x09\x0d\x0a]', '', ident).encode('utf-8')).digest()
    else:
        digits = re.sub(r'^urn:uuid:|[^0-9a-f]', '', ident.lower())
        if len(digits) != 32:
            return b''
        key = bytes.fromhex(digits)
    return bytes(a ^ b for a, b in zip(raw[:4], key))


def check_fonts(book):
    ' (lines, whether the ID that unlocks the fonts seems to have been changed) '
    media = {i.name: i.media for i in book.items.values()}
    fonts = [n for n in book.names if re.search(r'\.(otf|ttf|ttc|woff2?)$', n, re.I) or n in book.fonts_scrambled or 'font' in media.get(n, '')]
    stuck, unreadable, unlocked = [], [], 0
    for n in fonts:
        raw = book.read(n)
        if raw[:4] in FONT_STARTS:
            continue
        if n in book.fonts_scrambled and unscrambled(raw, book.fonts_scrambled[n], book.uid) in FONT_STARTS:
            unlocked += 1
        elif raw:
            (stuck if n in book.fonts_scrambled else unreadable).append(n)
    lines = []
    if stuck:
        lines.append(('warn', f"{count(len(stuck), 'font')} {'is' if len(stuck) == 1 else 'are'} scrambled and won't unlock, so readers use a plain font instead: "
                              f"{listed(map(base, stuck))}. That happens when a book's ID is changed."))
    if unreadable:
        lines.append(('warn', f"{count(len(unreadable), 'font')} can't be read, so readers use a plain font instead: {listed(map(base, unreadable))}. "
                              f"{'It looks' if len(unreadable) == 1 else 'They look'} scrambled, but nothing in the book says how to unlock {'it' if len(unreadable) == 1 else 'them'}."))
    if lines:
        return lines, bool(stuck)
    if unlocked:
        return [('ok', f'{count(len(fonts), "font")}. The publisher scrambled {"it" if len(fonts) == 1 else "them" if unlocked == len(fonts) else f"{unlocked} of them"}, which is normal, '
                       f'and {"it unlocks" if unlocked == 1 else "they unlock"} properly.')], False
    return ([('ok', f'{count(len(fonts), "font")}, all readable.' if len(fonts) > 1 else '1 font, and it can be read.')] if fonts else []), False
# }}}


# Cover {{{
def profile_name(icc):
    ' The name inside a colour profile, such as "U.S. Web Coated (SWOP) v2" '
    try:
        for i in range(min(struct.unpack('>I', icc[128:132])[0], 100)):
            tag, start, size = struct.unpack('>4sII', icc[132 + 12 * i:144 + 12 * i])
            d = icc[start:start + size]
            if tag == b'desc' and d[:4] == b'desc':
                name = d[12:12 + struct.unpack('>I', d[8:12])[0]].split(b'\0')[0].decode('latin-1').strip()
                return name if name.isascii() and name.isprintable() else ''
            if tag == b'desc' and d[:4] == b'mluc':
                length, at = struct.unpack('>II', d[20:28])
                return d[at:at + length].decode('utf-16-be', 'replace').strip('\0 ')
    except struct.error:
        pass
    return ''


def look_at_picture(raw):
    ' (width, height, colours, profile name), or None when the picture cannot be read '
    try:
        with Image.open(io.BytesIO(raw)) as im:
            icc = im.info.get('icc_profile') or b''
            colours = 'CMYK' if im.mode == 'CMYK' else 'Greyscale' if im.mode in ('L', 'LA', '1', 'I;16', 'I') else 'RGB'
            return im.width, im.height, colours, (profile_name(icc) or 'unnamed profile') if icc else ''
    except Exception:
        return None


def find_cover(book, pages):
    ' (the name of the cover picture, whether the book itself says so) '
    def is_picture(i):
        return i is not None and book.find(i.name) and (i.media.startswith('image/') or re.search(r'\.(jpe?g|png|gif|webp|svg)$', i.name, re.I))

    for i in book.items.values():
        if 'cover-image' in i.properties and is_picture(i):
            return i.name, True
    for name, value, _ in book.metas():
        if name.lower() == 'cover':
            i = book.items.get(value) or next((x for x in book.items.values() if x.href == value), None)
            if is_picture(i):
                return i.name, True
    first = next((i.name for i in book.spine if i and book.find(i.name)), None)
    shown = [book.resolve(p, a) for p, tag, a in pages.links if p == first and tag in ('img', 'image')]
    return next((n for n in shown if book.find(n)), None), False


def check_cover(book, pages, report):
    name, declared = find_cover(book, pages)
    for n in book.names:
        if re.search(r'\.jpe?g$', n, re.I):
            seen = look_at_picture(book.read(n))
            if seen and seen[2] == 'CMYK':
                report.cmyk.append((n, bool(seen[3])))
    if not name:
        return [('warn', "There's no cover picture.")]
    if name.lower().endswith('.svg'):
        return [('ok', 'The cover is a drawing (SVG), so it fits any screen.')]
    seen = look_at_picture(book.read(name))
    if not seen:
        return [('warn', f"The cover picture, {base(name)}, can't be read.")]
    width, height, colours, profile = seen
    report.cover = Cover(name, width, height, colours, profile, declared)
    usual = 'sRGB' if 'srgb' in profile.lower() else profile
    lines = [('ok' if width >= MIN_COVER_WIDTH and colours != 'CMYK' else 'note',
              f'{width} \u00d7 {height} pixels, {colours} ({usual or "no colour profile"}).')]
    if width < MIN_COVER_WIDTH:
        lines.append(('warn', f'It\'s under {MIN_COVER_WIDTH} pixels wide, so it may look soft on a big screen.'))
    if colours == 'CMYK':
        lines.append(('warn', "CMYK is for printing, and some readers show it in the wrong colours. It needs converting to sRGB."
                              + ('' if profile else " It has no colour profile, though, so nothing says what its colours should be. Use another picture instead.")))
    others = [n for n, _ in report.cmyk if n != name]
    if others:
        what = 'other picture' if colours == 'CMYK' else 'picture'
        lines.append(('note', f'{count(len(others), what)} in the book {"is" if len(others) == 1 else "are"} CMYK{" too" if colours == "CMYK" else ""}: {listed(map(base, others))}.'))
    if not declared:
        lines.append(('warn', "The book doesn't say which picture is its cover, so this is the first one in it. Some readers may show no cover."))
    return lines
# }}}


def details(book):
    ids = [is_isbn(t) for t in book.dc('identifier') + book.dc('source')] + [is_isbn(n) for name in book.names for n in re.findall(r'97[89]\d{10}', name)]
    return {'title': next(iter(book.dc('title')), ''), 'authors': book.dc('creator'), 'publisher': next(iter(book.dc('publisher')), ''),
            'isbn': next((i for i in ids if i), ''), 'version': (book.opf.get('version') or '').split('.')[0]}


SUMMARIES = {
    'calibre kindle': "Calibre made this from a Kindle book, so the publisher's own formatting is gone.",
    'calibre': "Calibre's converter rebuilt the pages, so the publisher's own formatting is gone.",
    'kindle': "This was made from a Kindle book, so it isn't the publisher's own EPUB.",
    'scan': "This was made from a scan, so it isn't the publisher's own file. Expect wrong words.",
    'rebuilt': "Another program rebuilt the pages, so this isn't the publisher's own file.",
    'converter': "This was made with a converter, so it probably isn't the publisher's own file.",
    'document': "This was made from a text document, so it probably isn't a big publisher's own file.",
}


def audit(path):
    ' Read the book and report on it '
    try:
        book = Book(path)
    except NotABook as e:
        return Report("Won't open", str(e))
    with book.zip:
        if book.locked:
            r = Report('Locked', "This copy is locked with DRM, so its pages can't be checked.")
            r.details = details(book)
            return r
        pages = Pages(book)
        converted, edited, touched, shop, notes, why, known_tool = find_marks(book, pages)
        fonts, id_changed = check_fonts(book)
        if id_changed:
            edited.append("The book's ID seems to have been changed, because its fonts no longer unlock.")
        apple = apple_series(book)
        late, when, usual = later_pages(book)
        if late:
            text = f"{count(len(late), 'page')} of text {'was' if len(late) == 1 else 'were'} saved again on {day(when)}, after the rest ({day(usual)}): {listed(map(base, late))}."
            (edited if touched or edited or apple else notes).append(text)

        d = details(book)
        if converted:
            kind = 'calibre kindle' if {'calibre', 'kindle'} <= why else next(k for k in SUMMARIES if k in why)
            r = Report('Converted', SUMMARIES[kind])
        elif edited:
            r = Report('Edited', f'This was changed after it was published, and that {"includes" if "kobo" in why else "may include"} the pages.')
        elif touched or apple:
            r = Report('Edited', "The book's details were changed after it was published, but the publisher's pages look untouched." if not apple else
                       f"This was edited so that it stacks in Apple Books{in_apple_books(apple)}. The publisher's pages look untouched.")
            r.details_only = True
        else:
            r = Report('Original', "There's no sign of a conversion or later changes.")
            if not (shop or known_tool or d['publisher'] or d['isbn']):
                r.sure = False
                r.summary += " But it has no publisher, ISBN or shop tag, so nothing shows who made it. It could be homemade."
        r.details = d
        r.tags = calibre_tags(book)
        r.apple = apple
        marks = [('bad', t) for t in converted] + [('warn', t) for t in edited + touched] + [('note', t) for t in shop + notes]
        if apple:
            marks.insert(0, ('apple', f"Edited for Apple series: Apple's numbers were added, so it stacks in Apple Books{in_apple_books(apple)}."))
        elif not (converted or edited or touched):
            marks.insert(0, ('ok', 'There are no marks from calibre, Sigil or a Kindle converter.'))
        r.add('Marks inside', marks)
        r.add('Reading order', check_order(book))
        r.add('Links, pictures and fonts', check_links(book, pages) + fonts)
        r.add('Cover', check_cover(book, pages, r))
        return r
