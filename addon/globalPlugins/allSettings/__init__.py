import weakref

import addonHandler
import globalPluginHandler
import globalVars
import gui
import wx
from gui.settingsDialogs import NVDASettingsDialog
from NVDAObjects.IAccessible.sysTreeView32 import TreeViewItem
from scriptHandler import script

from .dialog import AllSettingsDialog, TreeItemOverlay, isOurTree
from .options import AllSettingsOptionsPanel

addonHandler.initTranslation()


class GlobalPlugin(globalPluginHandler.GlobalPlugin):
	def __init__(self):
		super().__init__()
		self._menuItem = None
		self._dialogRef = None
		if globalVars.appArgs.secure:
			return
		NVDASettingsDialog.categoryClasses.append(AllSettingsOptionsPanel)
		icon = gui.mainFrame.sysTrayIcon
		# Translators: Item in NVDA's Preferences menu that opens the dialog with all settings.
		self._menuItem = icon.preferencesMenu.Append(wx.ID_ANY, _("All settings in one tree..."))
		icon.Bind(wx.EVT_MENU, self._open, self._menuItem)

	def terminate(self):
		if AllSettingsOptionsPanel in NVDASettingsDialog.categoryClasses:
			NVDASettingsDialog.categoryClasses.remove(AllSettingsOptionsPanel)
		if self._menuItem is not None:
			try:
				gui.mainFrame.sysTrayIcon.preferencesMenu.Remove(self._menuItem)
			except RuntimeError:
				pass
		super().terminate()

	def _open(self, evt=None):
		dialog = self._dialogRef() if self._dialogRef else None
		if dialog:
			dialog.Raise()
			dialog.SetFocus()
			return

		def create(parent):
			newDialog = AllSettingsDialog(parent)
			self._dialogRef = weakref.ref(newDialog)
			return newDialog

		gui.mainFrame.popupSettingsDialog(create)

	# Translators: Description of a command, shown in the Input Gestures dialog.
	# Translators: Title of the dialog, and the category of its command in the Input Gestures dialog.
	@script(description=_("Opens all NVDA settings in one tree"), category=_("All settings"))
	def script_openAllSettings(self, gesture):
		if not globalVars.appArgs.secure:
			wx.CallAfter(self._open)

	def chooseNVDAObjectOverlayClasses(self, obj, clsList):
		if TreeViewItem in clsList and isOurTree(obj.windowHandle):
			clsList.insert(0, TreeItemOverlay)
