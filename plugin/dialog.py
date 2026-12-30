__license__ = 'GPL v3'
__copyright__ = '2026, Smiggle2406'

import collections
import datetime
import filecmp
import os
import queue
import shutil
import subprocess
import traceback
from functools import partial
from html import escape

from calibre import browser
from calibre.constants import config_dir, ismacos
from calibre.gui2 import choose_files, choose_save_file, error_dialog, open_url, question_dialog
from calibre.gui2.widgets2 import Dialog
from calibre.ptempfile import PersistentTemporaryDirectory
from qt.core import (
    QAbstractItemView,
    QBrush,
    QColor,
    QDialogButtonBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPalette,
    QProgressBar,
    QPushButton,
    QSize,
    QSplitter,
    QStandardPaths,
    Qt,
    QTableWidget,
    QTableWidgetItem,
    QTextBrowser,
    QThread,
    QVBoxLayout,
    QWidget,
    pyqtSignal,
)

from calibre_plugins.epub_audit import audit, fixes, validator

BOOK, VERDICT, APPLE, COVER, PROBLEMS, CHECK = range(6)
TOOLS = os.path.join(config_dir, 'plugins', 'epub_audit')
SYMBOLS = {'ok': '\u2713', 'note': '\u2022', 'warn': '!', 'bad': '\u2717', 'apple': '\u2605'}
# For text on a light window, for text on a dark one, and behind white text
COLOURS = {'green': ('#23783a', '#66c983', '#23783a'), 'amber': ('#8f5b00', '#e8ad45', '#8f5b00'), 'red': ('#b3302f', '#f08a86', '#b3302f'),
           'blue': ('#1f6391', '#7cbcea', '#1f6391'), 'purple': ('#7b2fa8', '#d2a3f0', '#7b2fa8'), 'grey': ('#666666', '#a8a8a8', '#666666')}
VERDICT_COLOURS = {'Original': 'green', 'Edited': 'amber', 'Converted': 'red', "Won't open": 'red'}
LEVEL_COLOURS = {'ok': 'green', 'note': 'grey', 'warn': 'amber', 'bad': 'red', 'apple': 'purple'}
BADGE = 'QLabel {{ background: {}; color: white; border-radius: 6px; padding: 5px 12px; font-weight: bold; font-size: 15pt }}'
APPLE_LABEL = 'Edited for Apple series'
running = set()


# Finding the newest download {{{
def downloads_folder():
    return QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DownloadLocation) or os.path.expanduser('~/Downloads')


def when_added(paths):
    ' When each file arrived in its folder '
    ans = {}
    for p in paths:
        s = os.stat(p)
        ans[p] = max(s.st_mtime, s.st_birthtime if ismacos else s.st_ctime)
    if ismacos and paths:
        # Finder's "Date Added", because files that come out of a zip or through AirDrop keep their old dates
        try:
            out = subprocess.run(['/usr/bin/mdls', '-raw', '-name', 'kMDItemDateAdded'] + list(paths), stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10).stdout.decode('utf-8', 'replace')
            dates = out.rstrip('\0').split('\0')
            for p, text in zip(paths, dates if len(dates) == len(paths) else ()):
                try:
                    ans[p] = datetime.datetime.strptime(text.strip(), '%Y-%m-%d %H:%M:%S %z').timestamp()
                except ValueError:
                    pass
        except (OSError, subprocess.SubprocessError):
            pass
    return ans


def newest_epub(folder):
    ' (path, when it arrived) for the newest EPUB in the folder, or None '
    with os.scandir(folder) as entries:
        found = [e.path for e in entries if e.name.lower().endswith('.epub') and not e.name.startswith('.') and e.is_file()]
    return max(when_added(found).items(), key=lambda x: x[1], default=None)


def when(stamp):
    d, now = datetime.datetime.fromtimestamp(stamp), datetime.datetime.now()
    days = (now.date() - d.date()).days
    clock = f'{d:%I:%M %p}'.lstrip('0').lower()
    return f'today at {clock}' if days == 0 else f'yesterday at {clock}' if days == 1 else f'on {audit.day(d)}'
# }}}


# Background work {{{
class Worker(QThread):

    ' Does jobs one after another in the background, so the window stays usable '

    done = pyqtSignal(object, object, object)
    progress = pyqtSignal(int, int)

    def __init__(self):
        super().__init__()
        self.jobs, self.stopped = queue.Queue(), False
        self.finished.connect(lambda: running.discard(self))

    def add(self, job, then):
        self.jobs.put((job, then))
        if not self.isRunning():
            running.add(self)  # so that it isn't thrown away with the window while it's finishing something
            self.start()

    def stop(self):
        self.stopped = True
        self.jobs.put(None)

    def run(self):
        while True:
            job = self.jobs.get()
            if job is None or self.stopped:
                return
            job, then = job
            try:
                ans = job(self), None
            except validator.Stopped:
                return
            except Exception as e:
                ans = None, (e, getattr(e, 'details', '') or traceback.format_exc())
            if self.stopped:
                return
            self.done.emit(then, *ans)


def do_audit(path, worker):
    return audit.audit(path)


def do_fix(path, dest, wanted, worker):
    done = fixes.make_copy(path, dest, tags='tags' in wanted, pictures='colours' in wanted)
    return done, audit.audit(dest)


def do_save(db, book_id, path, worker):
    ' Put the fixed copy in the library. The file it replaces is kept, unless an older original is there already '
    kept = not db.has_format(book_id, 'ORIGINAL_EPUB') and bool(db.save_original_format(book_id, 'EPUB'))
    db.add_format(book_id, 'EPUB', path, replace=True, run_hooks=False)
    saved = db.format_abspath(book_id, 'EPUB')
    if not saved or not filecmp.cmp(saved, path, shallow=False):
        raise fixes.FixError("The file in calibre doesn't match the fixed copy, so check that there's enough space on the disk.")
    return saved, kept


def do_find_tools(worker):
    java = validator.find_java()
    return java, validator.jar_in(TOOLS) if java else None


def do_download(worker):
    validator.download(TOOLS, lambda url: browser().open_novisit(url, timeout=60), worker.progress.emit, lambda: worker.stopped)
    return validator.jar_in(TOOLS)


def do_check(java, jar, path, still_wanted, worker):
    if still_wanted():  # the book could have been fixed while this was waiting its turn
        return validator.run(java, jar, path, lambda: worker.stopped)
# }}}


class Row:

    ' One book in the window '

    def __init__(self, title, path, book_id=None):
        self.title, self.path, self.id = title, path, book_id
        self.report = self.first = None     # what the audit says now, and what it said before any fixes
        self.result = None                  # what epubcheck said, or why it was skipped
        self.fixed, self.fixes, self.done = None, set(), []
        self.version = 0                    # goes up whenever the file changes, so late answers about the old one are ignored

    @property
    def file(self):
        return self.fixed or self.path

    def possible(self):
        if not self.report:
            return set()
        tags, pictures = fixes.fixable(self.report)
        return ({'tags'} if tags else set()) | ({'colours'} if pictures else set())


class AuditDialog(Dialog):

    def __init__(self, gui, db=None, ids=()):
        self.gui, self.db = gui, db
        self.rows = [Row(db.field_for('title', i) or 'Unknown', db.format_abspath(i, 'EPUB'), i) for i in ids]
        self.quick, self.slow = Worker(), Worker()
        self.folder = PersistentTemporaryDirectory('_epub_audit')
        self.java = self.jar = None
        self.looked = self.downloading = self.saving = False
        self.pending = 0
        many = len(self.rows) > 1
        # calibre remembers a window's size by this name, so use a new name when the window needs more room
        super().__init__('EPUB Audit', 'epub-audit-list' if many else 'epub-audit-one', gui, default_buttons=QDialogButtonBox.StandardButton.Close)

    # Layout {{{
    def setup_ui(self):
        dark = self.palette().color(QPalette.ColorRole.Base).lightness() < 128
        self.colours = {name: c[1 if dark else 0] for name, c in COLOURS.items()}
        l = QVBoxLayout(self)

        if self.db is None:
            h = QHBoxLayout()
            self.source = QLabel('')
            self.source.setWordWrap(True)
            self.source.setTextFormat(Qt.TextFormat.RichText)
            self.other_button = QPushButton('&Check another file...', self)
            self.other_button.setAutoDefault(False)
            self.other_button.clicked.connect(self.choose_file)
            h.addWidget(self.source, 10), h.addWidget(self.other_button, 0, Qt.AlignmentFlag.AlignTop)
            l.addLayout(h)

        t = self.table = QTableWidget(len(self.rows), 6, self)
        t.setHorizontalHeaderLabels(['Book', 'Verdict', 'Apple series', 'Cover', 'To look at', 'epubcheck'])
        t.setColumnHidden(APPLE, True)  # until a book needs it
        t.verticalHeader().hide()
        t.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        t.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        t.setAlternatingRowColors(True)
        t.horizontalHeader().setSectionResizeMode(BOOK, QHeaderView.ResizeMode.Stretch)
        t.setVisible(len(self.rows) > 1)
        split, below = QSplitter(Qt.Orientation.Vertical, self), QWidget(self)
        split.addWidget(t), split.addWidget(below)
        split.setChildrenCollapsible(False), split.setStretchFactor(0, 1), split.setStretchFactor(1, 2)
        l.addWidget(split, 10)

        v = QVBoxLayout(below)
        v.setContentsMargins(0, 0, 0, 0)
        h = QHBoxLayout()
        self.badge, self.apple_badge, self.title = QLabel(''), QLabel(APPLE_LABEL), QLabel('')
        self.apple_badge.setStyleSheet(BADGE.format(COLOURS['purple'][2]))
        self.title.setWordWrap(True)
        self.title.setTextFormat(Qt.TextFormat.RichText)
        for w in (self.badge, self.apple_badge):
            h.addWidget(w, 0, Qt.AlignmentFlag.AlignTop)
        h.addWidget(self.title, 10)
        v.addLayout(h)
        self.text = QTextBrowser(self)
        self.text.setOpenLinks(False)
        self.text.anchorClicked.connect(self.link_clicked)
        v.addWidget(self.text, 10)

        self.msg = QLabel('')
        self.msg.setWordWrap(True)
        self.busy = QProgressBar(self)
        self.busy.setRange(0, 0), self.busy.hide()
        l.addWidget(self.msg), l.addWidget(self.busy)

        def button(text, tip, call):
            b = self.bb.addButton(text, QDialogButtonBox.ButtonRole.ActionRole)
            b.setAutoDefault(False), b.setToolTip(tip), b.clicked.connect(call)
            return b
        self.tags_button = button("Remove calibre's &tags", "Take out the leftovers calibre put in the contents file. This makes a fixed copy and doesn't change your book",
                                  partial(self.fix, 'tags'))
        self.colours_button = button('Convert &cover to sRGB', "Convert print colours (CMYK) to screen colours. This makes a fixed copy and doesn't change your book",
                                     partial(self.fix, 'colours'))
        self.undo_button = button('&Undo', 'Throw the fixed copy away', self.undo)
        self.save_button = button('&Save to calibre' if self.db else '&Save fixed copy...',
                                  'Put the fixed copy in your library, and keep the file it replaces as ORIGINAL_EPUB' if self.db else 'Save the fixed copy as a new file', self.save)
        l.addWidget(self.bb)

        t.itemSelectionChanged.connect(self.show_current)
        for w in (self.quick, self.slow):
            w.done.connect(self.job_done)
        self.slow.progress.connect(self.show_download)
        self.slow.add(do_find_tools, self.found_tools)
        if self.db is None:
            self.find_newest()
        else:
            self.begin()

    def sizeHint(self):
        return QSize(980, 760) if len(self.rows) > 1 else QSize(860, 660)
    # }}}

    # Choosing what to check {{{
    def find_newest(self):
        folder = downloads_folder()
        try:
            found = newest_epub(folder)
        except PermissionError:
            self.source.setText("<b>Calibre isn't allowed to look in your Downloads folder.</b><br>"
                                + ('In System Settings, open Privacy &amp; Security, then Files &amp; Folders, and turn on Downloads for calibre. '
                                   'Or choose the file yourself.' if ismacos else 'Choose the file yourself instead.'))
            return self.show_current()
        except OSError as e:
            self.source.setText(f"<b>Couldn't look in your Downloads folder.</b><br>{escape(str(e))}")
            return self.show_current()
        if not found:
            self.source.setText(f"<b>There aren't any EPUBs in your Downloads folder.</b><br>{escape(folder)}")
            return self.show_current()
        self.check_file(found[0], f'The newest EPUB in Downloads, added {when(found[1])}')

    def choose_file(self):
        paths = choose_files(self, 'epub-audit-file', 'Choose an EPUB to check', filters=[('EPUB books', ['epub'])], all_files=False, select_only_single_file=True)
        if paths and self.can_drop_fixes('Check another file without saving?'):
            self.check_file(paths[0], os.path.dirname(paths[0]))

    def check_file(self, path, where):
        size = os.path.getsize(path)
        self.source.setText(f'<b>{escape(os.path.basename(path))}</b><br>{escape(where)}, {size / 1e6:.1f} MB')
        self.rows = [Row(os.path.basename(path), path)]
        self.begin()
    # }}}

    # Checking {{{
    def begin(self):
        self.table.setRowCount(len(self.rows))
        for r in self.rows:
            if r.path:
                self.work(self.quick, partial(do_audit, r.path), partial(self.audited, r, r.version))
            self.fill_row(r)
        self.table.selectRow(0)
        self.show_current()

    def work(self, worker, job, then):
        if worker is self.quick:
            self.pending += 1
        worker.add(job, then)
        self.update_buttons()

    def job_done(self, then, ans, error):
        if self.sender() is self.quick:
            self.pending -= 1
        then(ans, error)
        self.update_buttons()

    def audited(self, row, version, report, error):
        if version != row.version or row not in self.rows:
            return
        if error:
            report = audit.Report("Won't open", 'Something went wrong while reading this book.')
            report.add('Details', [('bad', error[1])])
        row.report = row.first = report
        self.queue_check(row)
        self.fill_row(row)
        if self.pending == 0 and len(self.rows) > 1:
            self.sum_up()

    def sum_up(self):
        n = collections.Counter(self.verdict(r) for r in self.rows if r.report)
        parts = [f'{n[v]} {v[0].lower()}{v[1:]}' for v in ('Original', 'Original?', APPLE_LABEL, 'Edited (details only)', 'Edited', 'Converted', 'Locked', "Won't open") if n[v]]
        none = sum(1 for r in self.rows if not r.path)
        self.msg.setText(f'Checked {audit.count(sum(n.values()), "book")}: {", ".join(parts)}.' + (f' {audit.count(none, "book")} had no EPUB.' if none else ''))

    def found_tools(self, ans, error):
        self.looked = True
        if ans:
            self.java, self.jar = ans
        for r in self.rows:
            self.queue_check(r)
        self.refresh()

    def queue_check(self, row):
        if self.java and self.jar and row.report and row.report.verdict not in ('Locked', "Won't open"):
            row.result, version = None, row.version
            self.work(self.slow, partial(do_check, self.java, self.jar, row.file, lambda: row.version == version), partial(self.checked, row, version))

    def checked(self, row, version, result, error):
        if version == row.version and row in self.rows:
            row.result = error or result
            self.fill_row(row)

    def get_epubcheck(self):
        self.downloading = True
        self.show_download(0, validator.SIZE)
        self.work(self.slow, do_download, self.downloaded)
        self.refresh()

    def show_download(self, done, total):
        self.msg.setText(f'Downloading epubcheck, {done / 1e6:.0f} of {total / 1e6:.0f} MB...')

    def downloaded(self, jar, error):
        self.downloading, self.jar = False, jar
        self.msg.setText('' if error else 'Got epubcheck. From now on it runs by itself.')
        if error:
            e, details = error
            msg = str(e) if isinstance(e, validator.ValidatorError) else 'Something went wrong while downloading epubcheck.'
            error_dialog(self, "Couldn't get epubcheck", msg, det_msg=details, show=True)
        for r in self.rows:
            self.queue_check(r)
        self.refresh()
    # }}}

    # Showing the results {{{
    def refresh(self):
        for r in self.rows:
            self.fill_row(r)
        self.show_current()

    def verdict(self, row):
        r = row.report
        if not row.path:
            return 'No EPUB'
        if not r:
            return ''
        if r.details_only:
            return APPLE_LABEL if r.apple else 'Edited (details only)'
        return r.verdict + ('' if r.sure else '?')

    def verdict_colour(self, row):
        r = row.report
        if not r or not r.sure:
            return 'grey'
        return ('purple' if r.apple else 'blue') if r.details_only else VERDICT_COLOURS.get(r.verdict, 'grey')

    def check_status(self, row):
        ' What the epubcheck column says '
        if not row.report or row.report.verdict in ('Locked', "Won't open"):
            return ''
        if isinstance(row.result, validator.Result):
            return row.result.short
        if row.result:
            return "Didn't finish"
        return 'Checking...' if self.jar else '' if not self.looked else 'Not downloaded' if self.java else 'Needs Java'

    def fill_row(self, row):
        if row not in self.rows:
            return
        i, r = self.rows.index(row), row.report
        cover = f'{r.cover.width} \u00d7 {r.cover.height}' + (' CMYK' if r.cover.colours == 'CMYK' else '') if r and r.cover else ''
        problems = '' if not r else str(len(r.problems) or 'Nothing')
        apple = ' '.join(r.apple) or 'Yes' if r and r.apple else ''
        for c, text in enumerate((row.title, self.verdict(row) + (' *' if row.fixed else ''), apple, cover, problems if cover or r and r.sections else '', self.check_status(row))):
            it = QTableWidgetItem(text)
            if c in (BOOK, APPLE):
                it.setToolTip(text)
            if c == APPLE:
                it.setForeground(QBrush(QColor(self.colours['purple'])))
            if c == VERDICT:
                it.setForeground(QBrush(QColor(self.colours[self.verdict_colour(row)])))
                if row.fixed:
                    it.setToolTip("There's a fixed copy that isn't saved yet")
            self.table.setItem(i, c, it)
        # macOS draws the headings wider than Qt thinks they are, so leave plenty of room for them
        fm = self.table.horizontalHeader().fontMetrics()
        self.table.setColumnHidden(APPLE, not any(x.report and x.report.apple for x in self.rows))
        for c in (VERDICT, APPLE, COVER, PROBLEMS, CHECK):
            heading = fm.horizontalAdvance(self.table.horizontalHeaderItem(c).text()) + 32
            wanted = max(heading, self.table.sizeHintForColumn(c) + 12, self.table.columnWidth(c) if self.pending else 0)
            self.table.setColumnWidth(c, min(wanted, 230) if c == APPLE else wanted)
        if row is self.current():
            self.show_current()

    def current(self):
        i = self.table.currentRow()
        return self.rows[i] if 0 <= i < len(self.rows) else None

    def chosen(self):
        ' The books the buttons work on '
        picked = {i.row() for i in self.table.selectionModel().selectedRows()} if len(self.rows) > 1 else {0}
        return [r for i, r in enumerate(self.rows) if i in picked]

    def show_current(self):
        row = self.current()
        self.badge.setVisible(bool(row and (row.report or not row.path)))
        # When the pages were changed too, that comes first and this goes next to it
        self.apple_badge.setVisible(bool(row and row.report and row.report.apple and not row.report.details_only))
        if row is None:
            self.title.setText(''), self.text.setHtml('')
            return self.update_buttons()
        self.badge.setText(self.verdict(row))
        self.badge.setStyleSheet(BADGE.format(COLOURS[self.verdict_colour(row)][2]))
        r = row.report
        d = r.details if r else {}
        about = ', '.join(x for x in (d.get('publisher'), f'ISBN {d["isbn"]}' if d.get('isbn') else 'no ISBN' if d else '', f'EPUB {d["version"]}' if d.get('version') else '') if x)
        by = f' by {escape(audit.listed(d["authors"]))}' if d.get('authors') else ''
        self.title.setText(f'<b>{escape(d.get("title") or row.title)}</b>{by}' + (f'<br>{escape(about[0].upper() + about[1:])}' if about else ''))
        at = self.text.verticalScrollBar().value() if getattr(self, 'shown', None) is row else 0
        self.text.setHtml(self.report_html(row))
        self.text.verticalScrollBar().setValue(at)
        self.shown = row
        self.update_buttons()

    def report_html(self, row):
        r = row.report
        if not row.path:
            return '<p>This book has no EPUB in calibre, so there is nothing to check.</p>'
        if not r:
            return '<p>Checking...</p>'
        ans = [f'<p>{escape(r.summary)}</p>']
        if row.fixed:
            ans.insert(0, f'<p><b>This is a fixed copy, and it isn\'t saved yet.</b> {escape(" ".join(row.done))} Your own file hasn\'t changed.</p>')
        sections = [(title, [(level, escape(text).replace('\n', '<br>')) for level, text in lines]) for title, lines in r.sections]
        if r.verdict not in ('Locked', "Won't open"):
            sections.append(('epubcheck', self.check_lines(row)))
        for title, lines in sections:
            ans.append(f'<p style="margin-top:14px; margin-bottom:2px"><b>{title}</b></p><table cellspacing="0" cellpadding="2">')
            for level, text in lines:
                colour = self.colours[LEVEL_COLOURS[level]]
                if level == 'apple':
                    text = f'<b><span style="color:{colour}">{text}</span></b>'
                ans.append(f'<tr><td width="20" align="center"><span style="color:{colour}"><b>{SYMBOLS[level]}</b></span></td><td>{text}</td></tr>')
            ans.append('</table>')
        return ''.join(ans)

    def check_lines(self, row):
        ' The epubcheck part of the report, as HTML '
        if not self.looked:
            return [('note', 'Looking for Java...')]
        if not self.java:
            return [('note', 'Skipped, because Java isn\'t installed. It\'s free from <a href="https://adoptium.net/">adoptium.net</a>. After you install it, check the book again.')]
        if self.downloading:
            return [('note', 'Downloading...')]
        if not self.jar:
            return [('note', f'Not downloaded yet. <a href="get-epubcheck">Get epubcheck</a> ({validator.SIZE / 1e6:.0f} MB, just once). It\'s the W3C\'s free EPUB validator.')]
        if row.result is None:
            return [('note', 'Checking...')]
        if not isinstance(row.result, validator.Result):
            e, details = row.result
            known = isinstance(e, validator.ValidatorError)
            return [('note', f'{escape(str(e)) if known else "Something went wrong."} <a href="details">Show details</a>')]
        res = row.result
        if not res.messages:
            ans = [('ok', 'No errors or warnings.')]
        else:
            more = (f" {audit.count(res.fatal, 'of them is', 'of them are')} bad enough to stop a page opening in some readers." if res.fatal
                    else " Publishers' own files often have some, and most don't affect reading." if res.errors < 200 and row.report.verdict != 'Converted' else '')
            ans = [('bad' if res.fatal else 'warn' if res.errors else 'note', f'{res.short}.{more}')]
            for m in res.messages[:8]:
                times = f' ({m.times:,} times, first in {escape(m.where)})' if m.times > 1 else f' ({escape(m.where)})' if m.where else ''
                ans.append(('warn' if m.level == 'warning' else 'bad', f'{escape(m.text)}{times}'))
            if len(res.messages) > 8:
                ans.append(('note', f'And {audit.count(len(res.messages) - 8, "other kind")} of problem.'))
        app = validator.java_owner(self.java)
        ans.append(('note', f'Checked with epubcheck {validator.VERSION}' + (f', using the Java that comes with {escape(app)}.' if app else '.')))
        return ans

    def link_clicked(self, url):
        name = url.toString()
        if name == 'get-epubcheck':
            self.get_epubcheck()
        elif name == 'details':
            e, details = self.current().result
            error_dialog(self, "epubcheck didn't finish", str(e), det_msg=details, show=True)
        else:
            open_url(url)

    def update_buttons(self):
        rows, free = self.chosen() if self.rows else [], self.pending == 0 and not self.saving
        for fix, button in (('tags', self.tags_button), ('colours', self.colours_button)):
            button.setEnabled(free and any(fix in r.possible() for r in rows))
        pictures = {n for r in rows if r.report for n in fixes.fixable(r.report)[1]}
        covers = {r.report.cover.name for r in rows if r.report and r.report.cover}
        self.colours_button.setText('Convert &cover to sRGB' if pictures <= covers else 'Convert pi&ctures to sRGB')
        self.undo_button.setEnabled(free and any(r.fixed for r in rows))
        self.save_button.setEnabled(free and any(r.fixed for r in rows))
        self.busy.setVisible(self.pending > 0 or self.downloading)
        if self.db is None:
            self.other_button.setEnabled(free)
    # }}}

    # Fixing and saving {{{
    def fix(self, what):
        for r in self.chosen():
            if what in r.possible():
                r.version += 1
                wanted, dest = r.fixes | {what}, os.path.join(self.folder, f'{self.rows.index(r)}-{r.version}.epub')
                self.work(self.quick, partial(do_fix, r.path, dest, wanted), partial(self.fix_done, r, r.version, dest, wanted))

    def fix_done(self, row, version, dest, wanted, ans, error):
        if version != row.version or row not in self.rows:
            return
        if error:
            e, details = error
            msg = str(e) if isinstance(e, fixes.FixError) else 'Something went wrong while fixing it, so nothing was changed.'
            return error_dialog(self, f"Couldn't fix {row.title}", msg, det_msg=details, show=True)
        row.done, row.report = ans
        # Taking the marks out doesn't change what happened to the book
        for x in ('verdict', 'summary', 'sure', 'details_only'):
            setattr(row.report, x, getattr(row.first, x))
        row.fixed, row.fixes = dest, wanted
        self.queue_check(row)
        self.fill_row(row)
        self.msg.setText('Your own file hasn\'t changed. ' + ('Press Save to calibre to replace it with the fixed copy.' if self.db else 'Press Save fixed copy to keep the new one.'))

    def undo(self):
        for r in self.chosen():
            if r.fixed:
                self.forget_fix(r, r.first)
                self.queue_check(r)
                self.fill_row(r)
        self.msg.setText('')
        self.update_buttons()

    def forget_fix(self, row, report):
        row.version += 1
        row.report, row.fixed, row.fixes, row.done = report, None, set(), []

    def save(self):
        rows = [r for r in self.chosen() if r.fixed]
        if self.db is None:
            return self.save_file(rows[0])
        self.saving, self.saved_ids, self.failed = len(rows), [], []
        for r in rows:
            self.work(self.quick, partial(do_save, self.db, r.id, r.fixed), partial(self.save_done, r))

    def save_done(self, row, ans, error):
        self.saving -= 1
        if error:
            e, details = error
            self.failed.append(f'{row.title}: {e if isinstance(e, fixes.FixError) else details}')
        else:
            row.path, kept = ans
            self.saved_ids.append((row.id, kept))
            row.first = row.report
            result = row.result
            self.forget_fix(row, row.report)
            row.result = result
            if result is None:
                self.queue_check(row)
        self.fill_row(row)
        if self.saving:
            return
        if self.saved_ids:
            self.gui.library_view.model().refresh_ids([i for i, _ in self.saved_ids])
            self.gui.tags_view.recount()
            n = len(self.saved_ids)
            kept = sum(1 for _, k in self.saved_ids if k)
            self.msg.setText(f'Saved {audit.count(n, "book")} to calibre. ' + (
                f'The {"file it" if n == 1 else "files they"} replaced {"is" if n == 1 else "are"} kept as ORIGINAL_EPUB.' if kept == n
                else 'It already had an ORIGINAL_EPUB, so that was left alone.' if n == 1 else 'The files they replaced are kept as ORIGINAL_EPUB, except where a book already had one.'))
        if self.failed:
            error_dialog(self, "Couldn't save", f'{audit.count(len(self.failed), "book")} couldn\'t be saved.', det_msg='\n\n'.join(self.failed), show=True)

    def save_file(self, row):
        stem = os.path.splitext(row.path)[0]
        dest = choose_save_file(self, 'epub-audit-save', 'Save the fixed copy', filters=[('EPUB books', ['epub'])], all_files=False, initial_path=f'{stem} (fixed).epub')
        if not dest:
            return
        if not dest.lower().endswith('.epub'):
            dest += '.epub'
        try:
            shutil.copyfile(row.fixed, dest)
        except OSError as e:
            return error_dialog(self, "Couldn't save the copy", str(e), det_msg=traceback.format_exc(), show=True)
        result = row.result
        row.path, row.first = dest, row.report
        self.forget_fix(row, row.report)
        row.result = result
        if result is None:
            self.queue_check(row)
        self.source.setText(f'<b>{escape(os.path.basename(dest))}</b><br>{escape(os.path.dirname(dest))}, {os.path.getsize(dest) / 1e6:.1f} MB')
        self.fill_row(row)
        self.msg.setText(f'Saved as {os.path.basename(dest)}.')
        self.update_buttons()
    # }}}

    # Closing {{{
    def can_drop_fixes(self, title):
        n = sum(1 for r in self.rows if r.fixed)
        return not n or question_dialog(self, title, f'You have {"a fixed copy that isn" if n == 1 else f"{n} fixed copies that aren"}\'t saved. Your own files haven\'t changed.')

    def reject(self):
        if not self.saving and self.can_drop_fixes('Close without saving?'):
            super().reject()

    def done(self, r):
        for w in (self.quick, self.slow):
            w.done.disconnect(self.job_done)
            w.stop()
        shutil.rmtree(self.folder, ignore_errors=True)
        super().done(r)
    # }}}
