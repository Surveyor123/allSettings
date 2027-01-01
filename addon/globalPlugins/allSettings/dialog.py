import builtins
import os
import time
import weakref

import addonHandler
import api
import config
import controlTypes
import eventHandler
import gui
import ui
import wx
from gui import guiHelper, settingsDialogs
from gui.settingsDialogs import NVDASettingsDialog, SettingsDialog
from logHandler import log
from NVDAObjects.IAccessible import IAccessible

from . import mirror, options
from .help import addonFor, addonHelp, helpText, sectionFor

addonHandler.initTranslation()
mirror._ = _

# Tree window handle -> the dialog that owns the tree.
_dialogs = weakref.WeakValueDictionary()
_POINTER_MASK = 0xFFFFFFFFFFFFFFFF
# Wait this long after the last key press before filtering or reading help,
# so that typing and arrowing are never held up by work that is soon outdated.
_FILTER_DELAY_MS = 250
_HELP_DELAY_MS = 150
# Panels are not built in the background while the user is typing.
_TYPING_PAUSE_S = 1.0
# After a button is pressed, its panel may change later, for example when a
# background update check ends. Look for changes this often, this many times.
_WATCH_DELAY_MS = 500
_WATCH_COUNT = 120


def isOurTree(handle):
	return handle in _dialogs


def _entryFor(obj):
	dialog = _dialogs.get(obj.windowHandle)
	if not dialog:
		return None
	hItem = obj.treeview_hItem
	return dialog.entriesByHandle.get(hItem & _POINTER_MASK) if hItem else None


class TreeItemOverlay(IAccessible):
	"""Reports the items that mirror check boxes and radio buttons as such."""

	def _get_role(self):
		entry = _entryFor(self)
		if entry and entry.checked() is not None:
			if entry.kind == "radio":
				return controlTypes.Role.RADIOBUTTON
			return controlTypes.Role.CHECKBOX
		return super()._get_role()

	def _get_states(self):
		states = super()._get_states()
		entry = _entryFor(self)
		checked = entry.checked() if entry else None
		if checked is not None:
			if entry.kind != "radio":
				states.add(controlTypes.State.CHECKABLE)
			if checked:
				states.add(controlTypes.State.CHECKED)
		return states


def _filterLabel():
	# NVDA's own string, as used in the Input Gestures dialog.
	return builtins.pgettext("inputGestures", "&Filter by:")


# Panels that change global state merely by being created, so they are not mirrored.
# Earcons and Speech Rules switches itself off while its panel exists.
_SKIPPED_MODULES = ("globalPlugins.phoneticPunctuation.",)


# Categories that always edit the normal configuration, as in NVDA's settings dialog.
_NORMAL_ONLY = {
	"GeneralSettingsPanel",
	"AddonStorePanel",
	"RemoteSettingsPanel",
	"MathSettingsPanel",
	"PrivacyAndSecuritySettingsPanel",
}


def _signature(window):
	"""Return a cheap summary of a panel's controls, to notice that they changed."""
	result = []
	for child in window.GetChildren():
		if isinstance(child, wx.TopLevelWindow):
			continue
		count = getattr(child, "GetItemCount", None) or getattr(child, "GetCount", None)
		result.append(
			(child.GetId(), child.IsShown(), child.IsEnabled(), child.GetLabel(), count() if count else None),
		)
		result.extend(_signature(child))
	return result


def _activeProfileName():
	"""Return the name of the profile being edited, None for the normal configuration."""
	if len(config.conf.profiles) == 1:
		return None
	profile = config.conf.profiles[-1]
	if profile.name:
		return profile.name
	# The name can be missing on an active profile; its file is named after it.
	if profile.filename:
		return os.path.splitext(os.path.basename(profile.filename))[0]
	return None


class AllSettingsDialog(SettingsDialog):
	# Translators: Title of the dialog, and the category of its command in the Input Gestures dialog.
	title = _("All settings")
	# No help of its own, so controls without help show none.
	helpId = ""

	def __new__(cls, *args, **kwargs):
		# The plugin makes sure only one is open. Without this, NVDA refuses to
		# reopen the dialog while a closed instance is still referenced somewhere.
		# NVDA checks this here, not in __init__.
		kwargs["multiInstanceAllowed"] = True
		return super().__new__(cls, *args, **kwargs)

	def __init__(self, parent):
		super().__init__(
			parent,
			resizeable=True,
			multiInstanceAllowed=True,
			buttons={wx.OK, wx.CANCEL, wx.APPLY},
		)

	def makeSettings(self, sizer):
		helper = guiHelper.BoxSizerHelper(self, sizer=sizer)
		self.filterCtrl = helper.addLabeledControl(_filterLabel(), wx.TextCtrl)
		self.tree = wx.TreeCtrl(
			self,
			size=self.scaleSize((600, 450)),
			style=wx.TR_HIDE_ROOT | wx.TR_SINGLE | wx.TR_HAS_BUTTONS | wx.TR_LINES_AT_ROOT,
		)
		helper.addItem(self.tree, flag=wx.EXPAND, proportion=1)

		# The help field and its label share a panel, so both can be hidden.
		self.helpPanel = wx.Panel(self)
		helpSizer = wx.BoxSizer(wx.VERTICAL)
		# Translators: Label of the read-only field that shows the User Guide text for the selected item.
		helpSizer.Add(wx.StaticText(self.helpPanel, label=_("Help for this setting:")))
		self.helpCtrl = wx.TextCtrl(
			self.helpPanel,
			size=self.scaleSize((600, 120)),
			style=wx.TE_MULTILINE | wx.TE_READONLY,
		)
		helpSizer.Add(self.helpCtrl, flag=wx.EXPAND)
		self.helpPanel.SetSizer(helpSizer)
		helper.addItem(self.helpPanel, flag=wx.EXPAND)
		self.helpPanel.Show(not options.get("hideHelp"))

		self._closing = False
		# Bumped on every reload, to stop an older background loading chain.
		self._generation = 0
		# Profile state to restore when closing, if we switched to normal.
		self._restoreProfile = None
		self._loadPanels()
		# Item to select once the tree gets focus.
		self._pendingKey = None
		# Group items of the current tree, and the groups the user had open.
		self._groups = {}
		self._expanded = set()
		# Groups the user closed, which "show all expanded" must not reopen.
		self._closed = set()
		self._builtFiltered = False
		self._expandAll = options.get("expandAll")
		# Groups already opened because of that option, so that a group the user
		# closes afterwards stays closed.
		self._autoExpanded = set()
		# Pending timers, and when the filter was last typed in.
		self._filterTimer = None
		self._helpTimer = None
		self._watchTimer = None
		self._lastTyped = 0.0
		self._rebuilding = False

		_dialogs[self.tree.GetHandle()] = self
		self.filterCtrl.Bind(wx.EVT_TEXT, self._onFilterChanged)
		self.tree.Bind(wx.EVT_SET_FOCUS, self._onTreeFocus)
		self.tree.Bind(wx.EVT_KEY_DOWN, self._onTreeKey)
		self.tree.Bind(wx.EVT_TREE_SEL_CHANGED, self._onSelectionChanged)
		self.tree.Bind(wx.EVT_TREE_ITEM_EXPANDING, self._onExpanding)
		self.tree.Bind(wx.EVT_TREE_ITEM_EXPANDED, self._onExpanded)
		self.tree.Bind(wx.EVT_TREE_ITEM_COLLAPSED, self._onCollapsed)
		self.Bind(wx.EVT_CHAR_HOOK, self._onCharHook)
		self._updateTitle()
		self._refresh()
		# The active profile can change after the panels have been built.
		config.post_configProfileSwitch.register(self._onProfileSwitch)
		self.Bind(wx.EVT_ACTIVATE, self._onActivate)

	def _onProfileSwitch(self, **kwargs):
		wx.CallAfter(self._syncProfile)

	def _onActivate(self, event):
		event.Skip()
		if event.GetActive():
			wx.CallAfter(self._syncProfile)

	def _syncProfile(self):
		if not self or self._closing:
			return
		self._updateTitle()
		# A message box may have just closed, and the controls changed meanwhile.
		self._checkWatched()

	def _checkWatched(self):
		"""Update the tree, but only if a panel with a pressed button has changed."""
		# Try again later while a filter is pending.
		if self._filterTimer:
			return
		changed = False
		for index, old in list(self._watched.items()):
			new = _signature(self.panels[index])
			if new != old:
				self._watched[index] = new
				self._cache.pop(index, None)
				changed = True
		if changed:
			self._refresh()

	def _startWatch(self, remaining=_WATCH_COUNT):
		self._stopWatch()
		self._watchTimer = wx.CallLater(_WATCH_DELAY_MS, self._watch, remaining)

	def _stopWatch(self):
		if self._watchTimer:
			self._watchTimer.Stop()
		self._watchTimer = None

	def _watch(self, remaining):
		if not self or self._closing:
			return
		self._checkWatched()
		if remaining > 1:
			self._startWatch(remaining - 1)

	def _reloadPanels(self):
		"""Build the panels again so that they show the active profile's values."""
		treeHadFocus = self.tree.HasFocus()
		self.tree.DeleteAllItems()
		self._groups = {}
		self._autoExpanded.clear()
		self.host.Destroy()
		self._loadPanels()
		self._updateTitle()
		self._refresh()
		if treeHadFocus:
			self.tree.SetFocus()

	def _loadPanels(self):
		"""Prepare the categories. Each panel is only built when it is needed."""
		# The native panels are built inside a hidden window and never shown.
		self.host = wx.Panel(self)
		self.host.Hide()
		self.classes = [
			cls
			for cls in NVDASettingsDialog.categoryClasses
			if not cls.__module__.startswith(_SKIPPED_MODULES)
		]
		self.panels = [None] * len(self.classes)
		# Category index -> [(entry, lower case text to search)].
		self._cache = {}
		self._failed = set()
		# Categories whose settings have been added to the unfiltered tree.
		self._populated = set()
		self.changed = set()
		# Category index -> signature, for panels in which a button was pressed.
		self._watched = {}
		self.entriesByHandle = {}
		self._items = {}
		self._shape = None
		# Category or group item handle -> index of its category.
		self._groupIndexes = {}
		self._generation += 1
		wx.CallLater(500, self._preload, self._generation)

	def _panel(self, index):
		"""Return the panel of a category, building it on first use."""
		if self.panels[index] is None and index not in self._failed:
			cls = self.classes[index]
			try:
				panel = cls(self.host)
				panel.onPanelActivated()
				self.panels[index] = panel
			except Exception:
				log.exception(f"Could not load the settings category {cls.__name__}")
				self._failed.add(index)
		return self.panels[index]

	def _preload(self, generation):
		"""Build the remaining panels one at a time, so that filtering is quick."""
		if not self or self._closing or generation != self._generation:
			return
		if time.monotonic() - self._lastTyped < _TYPING_PAUSE_S:
			wx.CallLater(500, self._preload, generation)
			return
		for index, panel in enumerate(self.panels):
			if panel is None and index not in self._failed:
				self._panel(index)
				self._openBuilt(index)
				wx.CallLater(100, self._preload, generation)
				return

	def _openBuilt(self, index):
		"""With all branches expanded, open a category once its panel is ready."""
		if not self._expandAll or self._builtFiltered or index in self._failed:
			return
		category = self._groups.get((index, self.classes[index].title))
		if category is None:
			return
		# Expanding fills the category, through _onExpanding.
		self.tree.Expand(category)
		self._autoExpand()

	def _autoExpand(self):
		"""Open the groups of built panels that have not been opened yet."""
		# Parents were added first, so they are expanded before children.
		for groupKey, item in list(self._groups.items()):
			if groupKey not in self._autoExpanded and self.panels[groupKey[0]] is not None:
				self._autoExpanded.add(groupKey)
				self.tree.Expand(item)

	def _selectedIndex(self):
		item = self.tree.GetSelection()
		if not item.IsOk():
			return None
		data = self.tree.GetItemData(item)
		if data:
			return data[0]
		return self._groupIndexes.get(int(item.GetID()) & _POINTER_MASK)

	def _updateTitle(self):
		index = self._selectedIndex()
		cls = None if index is None else self.classes[index]
		profile = _activeProfileName()
		if not profile or (cls and cls.__name__ in _NORMAL_ONLY):
			# "normal configuration" is translated by NVDA itself.
			profile = builtins._("normal configuration")
		# NVDA reads this to announce "Editing profile ..." when the title changes.
		settingsDialogs.NvdaSettingsDialogActiveConfigProfile = profile
		category = f": {cls.title}" if cls else ""
		title = f"{self.title}{category} ({profile})"
		if self.GetTitle() != title:
			self.SetTitle(title)

	def _onSelectionChanged(self, event):
		event.Skip()
		if not self._rebuilding:
			wx.CallAfter(self._onSelected)

	def _onSelected(self):
		if not self:
			return
		self._updateTitle()
		if self._helpTimer:
			self._helpTimer.Stop()
		self._helpTimer = wx.CallLater(_HELP_DELAY_MS, self._updateHelp)

	def _updateHelp(self):
		if not self or not self.helpPanel.IsShown():
			return
		item = self.tree.GetSelection()
		if not item.IsOk():
			return
		data = self.tree.GetItemData(item)
		index = self._selectedIndex()
		text = ""
		addon = addonFor(self.classes[index]) if index is not None else None
		if addon:
			# NVDA's User Guide says nothing about add-on settings.
			if data:
				entry = data[1]
				# For an item of a list, the list's own label is the second choice.
				labels = [entry.label, *entry.path[1:][-1:]]
			else:
				labels = [self.tree.GetItemText(item)]
			text = addonHelp(addon, labels)
		elif data:
			text = helpText(data[1].control)
		elif index is not None:
			# Reading a category's help must not build its panel.
			panel = self.panels[index]
			text = helpText(panel) if panel else sectionFor(self.classes[index].helpId)
		# Translators: Shown in the help field when the User Guide has nothing for the selected item.
		text = text or _("No help for this item.")
		if self.helpCtrl.GetValue() != text:
			self.helpCtrl.ChangeValue(text)

	def _onCharHook(self, event):
		if event.ControlDown() and event.ShiftDown() and event.GetKeyCode() == ord("N"):
			self._switchToNormalProfile()
		else:
			event.Skip()

	def _switchToNormalProfile(self):
		if len(config.conf.profiles) == 1:
			ui.message(builtins._("normal configuration"))
			return
		if self.changed:
			answer = gui.messageBox(
				# Translators: Question asked when there are unsaved changes and the user presses Ctrl+Shift+N to edit the normal configuration.
				_("Apply your changes to the current profile before switching?"),
				self.title,
				wx.YES_NO | wx.CANCEL | wx.ICON_QUESTION,
				self,
			)
			if answer == wx.CANCEL or (answer == wx.YES and not self._save()):
				return
			if answer == wx.NO:
				self._discard()
		top = config.conf.profiles[-1]
		manualName = _activeProfileName() if top.manual else None
		disabledTriggers = config.conf.profileTriggersEnabled
		if disabledTriggers:
			config.conf.disableProfileTriggers()
		config.conf.manualActivateProfile(None)
		self._restoreProfile = (manualName, disabledTriggers)

		# The panels still hold the other profile's values, so build them again.
		self._reloadPanels()
		self.tree.SetFocus()
		ui.message(builtins._("normal configuration"))

	def _restore(self):
		self._closing = True
		self._stopFilterTimer()
		self._stopWatch()
		if self._helpTimer:
			self._helpTimer.Stop()
			# A kept timer refers back to the dialog and keeps it in memory.
			self._helpTimer = None
		settingsDialogs.NvdaSettingsDialogActiveConfigProfile = None
		config.post_configProfileSwitch.unregister(self._onProfileSwitch)
		if self._restoreProfile is None:
			return
		manualName, disabledTriggers = self._restoreProfile
		self._restoreProfile = None
		try:
			if disabledTriggers:
				config.conf.enableProfileTriggers()
			if manualName:
				config.conf.manualActivateProfile(manualName)
		except Exception:
			log.exception("Could not restore the configuration profile")

	def postInit(self):
		self.tree.SetFocus()

	def _collected(self, panelIndex, panel):
		"""Return the entries of a panel, walking its controls only when needed."""
		cached = self._cache.get(panelIndex)
		if cached is not None:
			return cached
		entries = mirror.collect(panel, [self.classes[panelIndex].title])
		if type(panel).__name__ == "RemoteSettingsPanel":
			# NVDA only masks the Remote Access key on secure screens,
			# but a tree reads it out just by arrowing past.
			key = getattr(panel, "key", None)
			for entry in entries:
				if key is not None and entry.control.GetId() == key.GetId():
					entry.secret = True
		cached = self._cache[panelIndex] = [(entry, entry.searchText()) for entry in entries]
		return cached

	def _visibleEntries(self):
		needle = self.filterCtrl.GetValue().strip().lower()
		for panelIndex in range(len(self.classes)):
			# A filter searches everything, so it needs every panel.
			if not needle and panelIndex not in self._populated:
				continue
			panel = self._panel(panelIndex)
			if panel is None:
				continue
			collected = self._collected(panelIndex, panel)
			if needle:
				found = {entry.key for entry, searchText in collected if needle in searchText}
				# The Advanced settings stay disabled until a check box is ticked,
				# so show that check box along with any match from its category.
				gate = getattr(panel, "enableControlsCheckBox", None)
				if found and gate is not None:
					found.add((gate.GetId(), None))
				entries = [entry for entry, _text in collected if entry.key in found]
			else:
				entries = [entry for entry, _text in collected]
			for entry in entries:
				# Settings that do not apply right now are left out. Buttons stay,
				# as they are often disabled only while they work.
				if entry.control.IsEnabled() or entry.kind == "button":
					yield panelIndex, entry

	def _shapeOf(self, entries):
		filtered = bool(self.filterCtrl.GetValue().strip())
		return (filtered, [(entry.key, entry.path) for _index, entry in entries])

	def _groupItem(self, parent, panelIndex, path):
		groupKey = (panelIndex, *path)
		if groupKey not in self._groups:
			item = self.tree.AppendItem(parent, path[-1])
			self._groups[groupKey] = item
			self._groupIndexes[int(item.GetID()) & _POINTER_MASK] = panelIndex
		return self._groups[groupKey]

	def _appendEntry(self, panelIndex, entry):
		parent = self.tree.GetRootItem()
		for depth in range(len(entry.path)):
			parent = self._groupItem(parent, panelIndex, entry.path[: depth + 1])
		item = self.tree.AppendItem(parent, entry.text())
		self.tree.SetItemData(item, (panelIndex, entry))
		self.entriesByHandle[int(item.GetID()) & _POINTER_MASK] = entry
		self._items[entry.key] = item

	def _groupKeyOf(self, event):
		"""Return the group the user opened or closed, None during our own changes."""
		event.Skip()
		if self._rebuilding or self._builtFiltered:
			return None
		item = event.GetItem()
		return next((key for key, group in self._groups.items() if group == item), None)

	def _onExpanded(self, event):
		key = self._groupKeyOf(event)
		if key is not None:
			self._expanded.add(key)
			self._closed.discard(key)

	def _onCollapsed(self, event):
		key = self._groupKeyOf(event)
		if key is not None:
			self._expanded.discard(key)
			self._closed.add(key)

	def _onExpanding(self, event):
		"""Fill in a category the first time it is opened."""
		event.Skip()
		item = event.GetItem()
		index = self._groupIndexes.get(int(item.GetID()) & _POINTER_MASK)
		if self._builtFiltered or index is None or index in self._populated:
			return
		self._populated.add(index)
		entries = list(self._visibleEntries())
		for panelIndex, entry in entries:
			if panelIndex == index:
				self._appendEntry(panelIndex, entry)
		if not self.tree.GetChildrenCount(item, False):
			self.tree.SetItemHasChildren(item, False)
		self._shape = self._shapeOf(entries)

	def _refresh(self):
		"""Update item texts in place, rebuilding only if the set of items changed."""
		filtered = bool(self.filterCtrl.GetValue().strip())
		if not filtered and self._expandAll:
			self._populated.update(i for i, panel in enumerate(self.panels) if panel is not None)
		if not filtered:
			self._populated.update(
				key[0] for key in self._expanded if len(key) == 2 and key[0] < len(self.classes)
			)
		entries = list(self._visibleEntries())
		shape = self._shapeOf(entries)
		if shape == self._shape:
			for panelIndex, entry in entries:
				item = self._items[entry.key]
				self.tree.SetItemData(item, (panelIndex, entry))
				self.entriesByHandle[int(item.GetID()) & _POINTER_MASK] = entry
				if self.tree.GetItemText(item) != entry.text():
					self.tree.SetItemText(item, entry.text())
			return False

		selected = self.tree.GetSelection()
		data = self.tree.GetItemData(selected) if selected.IsOk() else None
		previousKey = data[1].key if data else self._pendingKey
		previousGroup = None
		if selected.IsOk() and not data:
			previousGroup = next((k for k, item in self._groups.items() if item == selected), None)
		oldKeys = list(self._items)
		self._rebuilding = True
		self.tree.Freeze()
		try:
			self.tree.Unselect()
			self.tree.DeleteAllItems()
			self.entriesByHandle = {}
			self._items = {}
			self._groups = {}
			self._groupIndexes = {}
			self._shape = shape
			# Set before expanding anything, as _onExpanding reads it.
			self._builtFiltered = filtered
			root = self.tree.AddRoot("")
			byIndex = {}
			for panelIndex, entry in entries:
				byIndex.setdefault(panelIndex, []).append(entry)
			for panelIndex, cls in enumerate(self.classes):
				if panelIndex in self._failed or (filtered and panelIndex not in byIndex):
					continue
				category = self._groupItem(root, panelIndex, [cls.title])
				for entry in byIndex.get(panelIndex, []):
					self._appendEntry(panelIndex, entry)
				if not filtered and panelIndex not in self._populated:
					# Lets the category be opened before it has any items.
					self.tree.SetItemHasChildren(category, True)

			# While filtering, show the matches. Otherwise start with closed categories.
			if filtered:
				self.tree.ExpandAll()
			else:
				# Parents were added first, so they are expanded before children.
				for groupKey, item in list(self._groups.items()):
					built = self.panels[groupKey[0]] is not None
					wanted = self._expandAll and built and groupKey not in self._closed
					if wanted or groupKey in self._expanded:
						self.tree.Expand(item)
				if self._expandAll:
					self._autoExpand()
		finally:
			self.tree.Thaw()
			self._rebuilding = False
		# Selecting an item on Windows can pull focus into the tree,
		# so only do it when the tree already has focus.
		# If the selected item is gone, stay near it instead of going to the top.
		if previousKey in oldKeys and previousKey not in self._items:
			position = oldKeys.index(previousKey)
			nearby = [*reversed(oldKeys[:position]), *oldKeys[position + 1 :]]
			previousKey = next((key for key in nearby if key in self._items), None)
		self._pendingKey = previousKey
		if self.tree.HasFocus():
			if previousGroup in self._groups:
				self._pendingKey = None
				self.tree.SelectItem(self._groups[previousGroup])
			else:
				self._selectPending()
		return True

	def _selectPending(self):
		if self.tree.GetSelection().IsOk() and self._pendingKey is None:
			return
		item = self._items.get(self._pendingKey)
		if item is None:
			root = self.tree.GetRootItem()
			item, _cookie = self.tree.GetFirstChild(root)
		self._pendingKey = None
		if item.IsOk():
			self.tree.SelectItem(item)
			self.tree.EnsureVisible(item)

	def _onTreeFocus(self, event):
		event.Skip()
		wx.CallAfter(self._enterTree)

	def _enterTree(self):
		if not self:
			return
		# The tree must match the filter before the user reads it.
		self._flushFilter()
		self._selectPending()

	def _onFilterChanged(self, event):
		event.Skip()
		self._lastTyped = time.monotonic()
		self._stopFilterTimer()
		self._filterTimer = wx.CallLater(_FILTER_DELAY_MS, self._applyFilter)

	def _stopFilterTimer(self):
		if self._filterTimer:
			self._filterTimer.Stop()
			self._filterTimer = None

	def _flushFilter(self):
		if self._filterTimer:
			self._stopFilterTimer()
			self._refresh()

	def _applyFilter(self):
		self._filterTimer = None
		if not self or self._closing:
			return
		hadFocus = self.filterCtrl.HasFocus()
		self._refresh()
		if hadFocus and not self.filterCtrl.HasFocus():
			self.filterCtrl.SetFocus()
			self.filterCtrl.SetInsertionPointEnd()

	def _activate(self):
		item = self.tree.GetSelection()
		data = self.tree.GetItemData(item) if item.IsOk() else None
		if not data:
			if item.IsOk():
				self.tree.Toggle(item)
			return
		panelIndex, entry = data
		if not entry.control.IsEnabled():
			# Translators: Spoken when the user tries to change a setting that is disabled. {label} is the name of the setting.
			ui.message(_("{label} unavailable").format(label=entry.label))
			return
		wasCheck = entry.checked() is not None
		if not mirror.activate(entry, self):
			return
		# Choosing a row, which the buttons then act on, changes no setting.
		if entry.kind not in ("row", "rowChoice"):
			self.changed.add(panelIndex)
		self._cache.clear()
		self.tree.SetFocus()
		# A rebuild moves focus to a new item, which NVDA announces by itself.
		if not self._refresh() and wasCheck:
			wx.CallAfter(self._announceState)
		if entry.kind == "button":
			self._watched[panelIndex] = _signature(self.panels[panelIndex])
			self._startWatch()

	def _announceState(self):
		focus = api.getFocusObject()
		if isinstance(focus, TreeItemOverlay):
			eventHandler.queueEvent("stateChange", focus)

	def _jumpToCategory(self, forward):
		"""Select the next category, or the start of the current or previous one."""
		root = self.tree.GetRootItem()
		selected = self.tree.GetSelection()
		if not selected.IsOk():
			return
		# Find the category that holds the selected item.
		category = selected
		while self.tree.GetItemParent(category) != root:
			category = self.tree.GetItemParent(category)
		if forward:
			target = self.tree.GetNextSibling(category)
		elif category != selected:
			target = category
		else:
			target = self.tree.GetPrevSibling(category)
		if target.IsOk():
			self.tree.SelectItem(target)
			self.tree.EnsureVisible(target)

	def _onTreeKey(self, event):
		if event.ControlDown() and event.GetKeyCode() in (wx.WXK_LEFT, wx.WXK_RIGHT):
			self._jumpToCategory(event.GetKeyCode() == wx.WXK_RIGHT)
		elif event.GetKeyCode() == wx.WXK_SPACE:
			self._activate()
		else:
			event.Skip()

	def _enterActivatesOk_ctrlSActivatesApply(self, evt):
		# Enter changes the selected setting while the tree has focus.
		if evt.KeyCode in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER) and self.tree.HasFocus():
			self._activate()
		else:
			super()._enterActivatesOk_ctrlSActivatesApply(evt)

	def _save(self):
		"""Save the categories the user touched. Return False if one is not valid."""
		panels = [self.panels[index] for index in sorted(self.changed)]
		if not all(panel.isValid() for panel in panels):
			return False
		for panel in panels:
			panel.onSave()
		for panel in panels:
			panel.postSave()
		self.changed = set()
		return True

	def _discard(self):
		# A failing panel must not keep the dialog open or stop the others.
		for panel in filter(None, self.panels):
			try:
				panel.onDiscard()
			except Exception:
				log.exception(f"Could not discard changes in {type(panel).__name__}")
				voicePanel = getattr(panel, "voicePanel", None)
				if voicePanel is not None:
					# NVDA's handler failed before restoring the voice settings.
					try:
						voicePanel.getSettings().loadSettings()
					except Exception:
						# The synthesizer itself has failed. The dialog must still close.
						log.exception("Could not reload the voice settings")
		self.changed = set()

	def onOk(self, evt):
		if not self._save():
			return
		self._restore()
		super().onOk(evt)

	def _applyOptions(self):
		"""Take over changes to the add-on's own options."""
		show = not options.get("hideHelp")
		if show != self.helpPanel.IsShown():
			self.helpPanel.Show(show)
			self.Layout()
		expandAll = options.get("expandAll")
		if expandAll != self._expandAll:
			self._expandAll = expandAll
			self._autoExpanded.clear()
			self._closed.clear()
			# Rebuild the tree, so that the option takes effect.
			self._shape = None

	def onApply(self, evt):
		if not self._save():
			return
		self._cache.clear()
		self._applyOptions()
		self._refresh()
		super().onApply(evt)

	def onCancel(self, evt):
		self._discard()
		self._restore()
		super().onCancel(evt)
