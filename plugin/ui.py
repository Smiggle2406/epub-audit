__license__ = 'GPL v3'
__copyright__ = '2026, Smiggle2406'

from calibre.gui2 import error_dialog
from calibre.gui2.actions import InterfaceAction
from qt.core import QToolButton


class AuditAction(InterfaceAction):
    name = 'EPUB Audit'
    action_spec = ('Check EPUB', None, "Find out whether an EPUB is still the publisher's original", None)
    popup_type = QToolButton.ToolButtonPopupMode.InstantPopup
    action_add_menu = True
    dont_add_to = frozenset(['context-menu-device', 'toolbar-device', 'menubar-device'])

    def genesis(self):
        self.qaction.setIcon(get_icons('images/icon.png', self.name))  # noqa: F821 (calibre provides get_icons)
        menu = self.qaction.menu()
        self.create_menu_action(menu, 'epub-audit-newest-download', 'Check newest download', triggered=self.check_newest,
                                description='Check the newest EPUB in your Downloads folder before you add it to calibre')
        self.create_menu_action(menu, 'epub-audit-selected-books', 'Check selected books', triggered=self.check_selected,
                                description='Check the books that are selected in your library')

    def check_newest(self):
        from calibre_plugins.epub_audit.dialog import AuditDialog
        AuditDialog(self.gui).exec()

    def check_selected(self):
        ids = []
        if self.gui.current_view() is self.gui.library_view:
            ids = list(self.gui.library_view.get_selected_ids())
        if not ids:
            return error_dialog(self.gui, 'No books selected', 'Select one or more books in your library, then try again.', show=True)
        from calibre_plugins.epub_audit.dialog import AuditDialog
        AuditDialog(self.gui, self.gui.current_db.new_api, ids).exec()
