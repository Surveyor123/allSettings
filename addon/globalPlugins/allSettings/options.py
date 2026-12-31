"""The add-on's own options, shown as a category in NVDA's settings."""

import addonHandler
import config
import wx
from gui import guiHelper
from gui.settingsDialogs import SettingsPanel

addonHandler.initTranslation()

SECTION = "allSettings"

config.conf.spec[SECTION] = {
	"expandAll": "boolean(default=False)",
	"hideHelp": "boolean(default=False)",
}


def get(key):
	return config.conf[SECTION][key]


class AllSettingsOptionsPanel(SettingsPanel):
	# Translators: Name of the add-on's category in NVDA's settings.
	title = _("All settings in one tree")
	# No help of its own in NVDA's User Guide.
	helpId = ""

	def makeSettings(self, settingsSizer):
		helper = guiHelper.BoxSizerHelper(self, sizer=settingsSizer)
		# Translators: Check box in the add-on's settings.
		self.expandAllCheckBox = helper.addItem(wx.CheckBox(self, label=_("Show all &branches expanded")))
		self.expandAllCheckBox.SetValue(get("expandAll"))
		# Translators: Check box in the add-on's settings.
		self.hideHelpCheckBox = helper.addItem(wx.CheckBox(self, label=_("Do &not show help text")))
		self.hideHelpCheckBox.SetValue(get("hideHelp"))

	def onSave(self):
		config.conf[SECTION]["expandAll"] = self.expandAllCheckBox.GetValue()
		config.conf[SECTION]["hideHelp"] = self.hideHelpCheckBox.GetValue()
