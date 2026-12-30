"""AppKit menus and modal document decisions for the WebKit window."""
import json
import objc
from concurrent.futures import Future

import AppKit as A
import WebKit
from PyObjCTools import AppHelper


def on_main(callback):
    result = Future()

    def perform():
        try:
            result.set_result(callback())
        except Exception as error:
            result.set_exception(error)

    AppHelper.callAfter(perform)
    return result.result()


def ask_save(name):
    alert = A.NSAlert.alloc().init()
    alert.setMessageText_(f'Save changes to “{name}”?')
    alert.setInformativeText_('Your changes will be lost if you don’t save them.')
    alert.addButtonWithTitle_('Save')
    alert.addButtonWithTitle_('Cancel').setKeyEquivalent_('\x1b')
    alert.addButtonWithTitle_('Don’t Save')
    return {1000: 'save', 1002: 'discard'}.get(alert.runModal(), 'cancel')


def submenu(parent, name):
    item = parent.addItemWithTitle_action_keyEquivalent_(name, None, '')
    menu = A.NSMenu.alloc().initWithTitle_(name)
    item.setSubmenu_(menu)
    return menu


class ReaderMenu(A.NSObject):
    def dispatch_(self, sender):
        command = sender.representedObject()
        if command == 'close':
            self.request_close(document_only=True)
        else:
            self.invoke(command)

    @objc.python_method
    def invoke(self, command):
        self.webview.evaluateJavaScript_completionHandler_(
            'void documentCommand(' + json.dumps(str(command)) + ')', None)

    @objc.python_method
    def request_close(self, document_only=False):
        if self.close_pending:
            return
        self.close_pending = True

        def decided(approved, error):
            if error or not approved:
                self.close_pending = False
                return
            # A pywebview API call always tries to send a reply. Closing from
            # inside one strands its reply thread after the Cocoa loop exits.
            AppHelper.callAfter(self.webview.window().close)

        self.webview.callAsyncJavaScript_arguments_inFrame_inContentWorld_completionHandler_(
            'return await prepareClose(documentOnly)', {'documentOnly': document_only},
            None, WebKit.WKContentWorld.pageWorld(), decided)

    @objc.python_method
    def refresh(self):
        self.recent.removeAllItems()
        for index, path in enumerate(self.paths):
            label = path.name
            if sum(other.name == label for other in self.paths) > 1:
                label += ' — ' + str(path.parent)
            self.add(self.recent, label, f'recent:{index}').setToolTip_(str(path))
        self.recent.addItem_(A.NSMenuItem.separatorItem())
        self.add(self.recent, 'Clear Menu', 'clearRecent')

    @objc.python_method
    def add(self, menu, title, command, key=''):
        item = menu.addItemWithTitle_action_keyEquivalent_(title, 'dispatch:', key.lower())
        item.setTarget_(self)
        item.setRepresentedObject_(command)
        if key.isupper():
            item.setKeyEquivalentModifierMask_(A.NSEventModifierFlagCommand | A.NSEventModifierFlagShift)
        return item

    @objc.python_method
    def install(self, view, paths):
        self.webview = view
        self.close_pending = False
        self.paths = paths
        app = A.NSApplication.sharedApplication()
        bar = app.mainMenu()
        while bar.numberOfItems() > 1:
            bar.removeItemAtIndex_(1)
        app_menu = bar.itemAtIndex_(0).submenu()
        settings = A.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_('Settings…', 'dispatch:', ',')
        settings.setTarget_(self)
        settings.setRepresentedObject_('settings')
        app_menu.insertItem_atIndex_(settings, 2)
        file = submenu(bar, 'File')
        self.add(file, 'New', 'new', 'n')
        self.add(file, 'Open…', 'open', 'o')
        self.recent = submenu(file, 'Open Recent')
        self.refresh()
        file.addItem_(A.NSMenuItem.separatorItem())
        self.add(file, 'Close', 'close', 'w')
        self.add(file, 'Save', 'save', 's')
        self.add(file, 'Save As…', 'saveAs', 'S')
        self.add(file, 'Revert to Saved…', 'revert')
        file.addItem_(A.NSMenuItem.separatorItem())
        self.add(file, 'Export Audio…', 'export', 'E')
        edit = submenu(bar, 'Edit')
        self.add(edit, 'Undo', 'undo', 'z')
        self.add(edit, 'Redo', 'redo', 'Z')
        edit.addItem_(A.NSMenuItem.separatorItem())
        for title, action, key in [('Cut','cut:', 'x'), ('Copy','copy:', 'c'), ('Paste','paste:', 'v'),
                                   ('Select All','selectAll:', 'a')]:
            edit.addItemWithTitle_action_keyEquivalent_(title, action, key)
        self.add(edit, 'Find and Replace…', 'openSearchPanel', 'f')
        self.add(edit, 'Find Next', 'findNext', 'g')
        self.add(edit, 'Find Previous', 'findPrevious', 'G')
        formatting = submenu(edit, 'Markdown')
        for title, command, key in [('Bold','bold','b'), ('Italic','italic','i'), ('Link','link','k'),
                                    ('Inline Code','code',''), ('Code Block','fence',''), ('Heading','heading',''),
                                    ('Quote','quote',''), ('Bullet List','bullet',''), ('Numbered List','numbered',''),
                                    ('Strikethrough','strike','')]:
            self.add(formatting, title, command, key)
        view_menu = submenu(bar, 'View')
        for title, command, key in [('Reader','reader','1'), ('Split Editor','split','2'),
                                    ('Source Editor','source','3'), ('Toggle Voice Settings','sidebar','\\')]:
            self.add(view_menu, title, command, key)
        fullscreen = view_menu.addItemWithTitle_action_keyEquivalent_('Enter Full Screen', 'toggleFullScreen:', 'f')
        fullscreen.setKeyEquivalentModifierMask_(A.NSEventModifierFlagCommand | A.NSEventModifierFlagControl)
        playback = submenu(bar, 'Playback')
        self.add(playback, 'Play or Pause', 'play', '\r')
        self.add(playback, 'Stop', 'stop', '.')
        self.add(playback, 'Previous Paragraph', 'previous', '[')
        self.add(playback, 'Next Paragraph', 'next', ']')
        windows = submenu(bar, 'Window')
        windows.addItemWithTitle_action_keyEquivalent_('Minimize', 'performMiniaturize:', 'm')
        windows.addItemWithTitle_action_keyEquivalent_('Zoom', 'performZoom:', '')
        windows.addItemWithTitle_action_keyEquivalent_('Bring All to Front', 'arrangeInFront:', '')
        app.setWindowsMenu_(windows)
        help_menu = submenu(bar, 'Help')
        self.add(help_menu, 'QwenTTS Reader Help', 'help', '?')
        app.setHelpMenu_(help_menu)
