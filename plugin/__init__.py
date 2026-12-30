__license__ = 'GPL v3'
__copyright__ = '2026, Smiggle2406'

from calibre.customize import InterfaceActionBase


class EpubAudit(InterfaceActionBase):
    name = 'EPUB Audit'
    description = "Checks whether an EPUB is still the publisher's original, or has been edited or converted"
    supported_platforms = ['windows', 'osx', 'linux']
    author = 'Smiggle2406'
    version = (1, 0, 0)
    minimum_calibre_version = (7, 0, 0)
    actual_plugin = 'calibre_plugins.epub_audit.ui:AuditAction'

    def is_customizable(self):
        return False
