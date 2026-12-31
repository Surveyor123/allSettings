"""Turn the controls of a native NVDA settings panel into a flat list of entries.

The panel stays the single source of truth: an entry reads from its wx control,
and changing an entry changes the control and fires the control's own event, so
NVDA's handlers and onSave keep doing the real work.
"""

import wx

_NUMERIC = (wx.Slider, wx.SpinCtrl)


class Entry:
	def __init__(self, kind, path, control, label, index=None):
		self.kind = kind
		# Labels of the groups above this entry, starting with the category.
		self.path = path
		self.control = control
		self.label = label
		self.index = index
		# Secret values are never put into the tree.
		self.secret = kind == "text" and control.HasFlag(wx.TE_PASSWORD)

	@property
	def key(self):
		return (self.control.GetId(), self.index)

	def checked(self):
		if self.kind == "row":
			return self.control.IsSelected(self.index)
		if self.kind == "rowCheck":
			return self.control.IsItemChecked(self.index)
		if self.kind == "check":
			return self.control.IsChecked()
		if self.kind == "listCheck":
			return self.control.IsChecked(self.index)
		if self.kind == "listSelect":
			return self.control.IsSelected(self.index)
		if self.kind == "radio":
			# A radio group has an index, a single radio button does not.
			if self.index is None:
				return self.control.GetValue()
			return self.control.GetSelection() == self.index
		return None

	def text(self):
		text = self.label
		if self.kind in ("row", "rowCheck"):
			text = _rowText(self.control, self.index)
		elif self.kind == "rowChoice":
			row = self.control.GetFirstSelected()
			text = f"{self.label}: {_rowText(self.control, row) if row >= 0 else ''}"
		elif self.kind == "choice":
			text = f"{self.label}: {self.control.GetStringSelection()}"
		elif self.secret:
			# A fixed mask, so the length is not revealed.
			value = "**" if self.control.GetValue() else ""
			text = f"{self.label}: {value}"
		elif self.kind in ("number", "text", "combo"):
			text = f"{self.label}: {self.control.GetValue()}"
		if not self.control.IsEnabled():
			# Translators: Shown for a disabled setting in the tree. {text} is the setting and its value.
			text = _("{text} (unavailable)").format(text=text)
		return text

	def searchText(self):
		parts = [*self.path, self.label]
		if self.kind in ("row", "rowCheck"):
			parts.append(_rowText(self.control, self.index))
		if self.kind == "rowChoice":
			parts.extend(_rowTexts(self.control))
		if self.kind in ("choice", "combo"):
			parts.extend(self.control.GetStrings())
		return " ".join(parts).lower()


def _clean(label):
	return wx.Control.RemoveMnemonics(label).strip().rstrip(":").strip()


def _rowText(control, row):
	"""Return a list row as one line: the first column, then "heading: value" pairs."""
	if row >= control.GetItemCount():
		# The row has been removed and the tree is about to be rebuilt.
		return ""
	if not control.InReportView():
		return control.GetItemText(row)
	parts = [control.GetItemText(row, 0)]
	for column in range(1, control.GetColumnCount()):
		value = control.GetItemText(row, column)
		if value:
			parts.append(f"{control.GetColumn(column).GetText()}: {value}")
	return "; ".join(parts)


def _rowTexts(control):
	return [_rowText(control, row) for row in range(control.GetItemCount())]


def _sizerLabel(control):
	"""Return the text placed just before the control in its sizer.

	The order of a window's children is not enough: the voice settings move
	their controls in the tab order, which separates them from their labels.
	"""
	sizer = control.GetContainingSizer()
	if sizer is None:
		return ""
	previous = None
	for item in sizer.GetChildren():
		window = item.GetWindow()
		if window is None:
			# A spacer or a nested sizer.
			continue
		if window.GetId() == control.GetId():
			break
		previous = window
	return _clean(previous.GetLabel()) if isinstance(previous, wx.StaticText) else ""


def collect(window, path):
	entries = []
	pendingLabel = ""
	for child in window.GetChildren():
		if not child.IsShown() or isinstance(child, wx.TopLevelWindow):
			continue
		if isinstance(child, wx.StaticText):
			pendingLabel = _clean(child.GetLabel())
			continue
		label = _sizerLabel(child) or pendingLabel
		pendingLabel = ""
		if isinstance(child, wx.BookCtrlBase):
			# Tabs and similar: every page becomes a branch, not just the visible one.
			for index in range(child.GetPageCount()):
				page = _clean(child.GetPageText(index))
				entries.extend(collect(child.GetPage(index), [*path, page] if page else path))
		elif isinstance(child, wx.StaticBox):
			title = _clean(child.GetLabel())
			entries.extend(collect(child, [*path, title] if title else path))
		elif isinstance(child, wx.CheckBox):
			entries.append(Entry("check", path, child, _clean(child.GetLabel())))
		elif isinstance(child, wx.RadioButton):
			entries.append(Entry("radio", path, child, _clean(child.GetLabel())))
		elif isinstance(child, wx.RadioBox):
			title = _clean(child.GetLabel())
			group = [*path, title] if title else path
			for index in range(child.GetCount()):
				entries.append(Entry("radio", group, child, _clean(child.GetString(index)), index))
		elif isinstance(child, wx.ListCtrl):
			if child.HasFlag(wx.LC_SINGLE_SEL) and not child.HasCheckBoxes():
				# One item that shows the chosen row, like a combo box.
				entries.append(Entry("rowChoice", path, child, label))
			else:
				kind = "rowCheck" if child.HasCheckBoxes() else "row"
				for row in range(child.GetItemCount()):
					entries.append(Entry(kind, [*path, label], child, child.GetItemText(row), row))
		elif isinstance(child, wx.CheckListBox):
			for index in range(child.GetCount()):
				entries.append(Entry("listCheck", [*path, label], child, child.GetString(index), index))
		elif isinstance(child, wx.ListBox):
			if child.HasFlag(wx.LB_MULTIPLE) or child.HasFlag(wx.LB_EXTENDED):
				for index in range(child.GetCount()):
					entries.append(Entry("listSelect", [*path, label], child, child.GetString(index), index))
			else:
				entries.append(Entry("choice", path, child, label))
		elif isinstance(child, wx.ComboBox):
			kind = "choice" if child.HasFlag(wx.CB_READONLY) else "combo"
			entries.append(Entry(kind, path, child, label))
		elif isinstance(child, wx.Choice):
			entries.append(Entry("choice", path, child, label))
		elif isinstance(child, _NUMERIC):
			entries.append(Entry("number", path, child, label))
		elif isinstance(child, wx.Button):
			entries.append(Entry("button", path, child, _clean(child.GetLabel())))
		elif isinstance(child, wx.TextCtrl):
			entries.append(Entry("text", path, child, label))
		else:
			# A container, such as the voice panel inside the speech panel.
			entries.extend(collect(child, path))
	return entries


def _fire(control, eventType, intValue=0, string=""):
	event = wx.CommandEvent(eventType.typeId, control.GetId())
	event.SetEventObject(control)
	event.SetInt(intValue)
	event.SetString(string)
	control.GetEventHandler().ProcessEvent(event)


def activate(entry, parent):
	"""Change the entry's control. Return True if something may have changed."""
	control = entry.control
	if entry.kind == "rowChoice":
		rows = _rowTexts(control)
		if not rows:
			return False
		current = control.GetFirstSelected()
		with wx.SingleChoiceDialog(parent, entry.label, entry.label, rows) as dialog:
			dialog.SetSelection(max(current, 0))
			if dialog.ShowModal() != wx.ID_OK:
				return False
			row = dialog.GetSelection()
		# The list sends its own events, so the panel's handlers follow.
		control.Select(row)
		control.Focus(row)
	elif entry.kind in ("row", "rowCheck"):
		row = entry.index
		if entry.kind == "rowCheck":
			control.CheckItem(row, not control.IsItemChecked(row))
		else:
			# The list sends its own events, so the panel's handlers follow.
			control.Select(row, on=not control.IsSelected(row))
			control.Focus(row)
	elif entry.kind == "check":
		value = not control.IsChecked()
		control.SetValue(value)
		_fire(control, wx.EVT_CHECKBOX, int(value))
	elif entry.kind == "listCheck":
		control.Check(entry.index, not control.IsChecked(entry.index))
		_fire(control, wx.EVT_CHECKLISTBOX, entry.index)
	elif entry.kind == "listSelect":
		if control.IsSelected(entry.index):
			control.Deselect(entry.index)
		else:
			control.SetSelection(entry.index)
		_fire(control, wx.EVT_LISTBOX, entry.index, control.GetString(entry.index))
	elif entry.kind == "radio":
		if entry.checked():
			return False
		if entry.index is None:
			control.SetValue(True)
			_fire(control, wx.EVT_RADIOBUTTON, 1)
		else:
			control.SetSelection(entry.index)
			_fire(control, wx.EVT_RADIOBOX, entry.index, control.GetString(entry.index))
	elif entry.kind == "combo":
		with wx.Dialog(parent, title=entry.label) as dialog:
			sizer = wx.BoxSizer(wx.VERTICAL)
			sizer.Add(wx.StaticText(dialog, label=entry.label), flag=wx.ALL, border=8)
			combo = wx.ComboBox(dialog, value=control.GetValue(), choices=control.GetStrings())
			sizer.Add(combo, flag=wx.ALL | wx.EXPAND, border=8)
			sizer.Add(dialog.CreateButtonSizer(wx.OK | wx.CANCEL), flag=wx.ALL, border=8)
			dialog.SetSizerAndFit(sizer)
			combo.SetFocus()
			if dialog.ShowModal() != wx.ID_OK or combo.GetValue() == control.GetValue():
				return False
			value = combo.GetValue()
		# SetValue sends the text event itself.
		control.SetValue(value)
		index = control.FindString(value)
		if index != wx.NOT_FOUND:
			control.SetSelection(index)
			_fire(control, wx.EVT_COMBOBOX, index, value)
	elif entry.kind == "choice":
		count = control.GetCount()
		if not count:
			return False
		current = control.GetSelection()
		if count <= 5:
			index = (current + 1) % count
		else:
			with wx.SingleChoiceDialog(parent, entry.label, entry.label, control.GetStrings()) as dialog:
				dialog.SetSelection(max(current, 0))
				if dialog.ShowModal() != wx.ID_OK:
					return False
				index = dialog.GetSelection()
		control.SetSelection(index)
		if isinstance(control, wx.ListBox):
			eventType = wx.EVT_LISTBOX
		elif isinstance(control, wx.ComboBox):
			eventType = wx.EVT_COMBOBOX
		else:
			eventType = wx.EVT_CHOICE
		_fire(control, eventType, index, control.GetString(index))
	elif entry.kind == "number":
		current = control.GetValue()
		with wx.Dialog(parent, title=entry.label) as dialog:
			sizer = wx.BoxSizer(wx.VERTICAL)
			sizer.Add(wx.StaticText(dialog, label=entry.label), flag=wx.ALL, border=8)
			spin = wx.SpinCtrl(dialog, min=control.GetMin(), max=control.GetMax(), initial=current)
			sizer.Add(spin, flag=wx.ALL | wx.EXPAND, border=8)
			sizer.Add(dialog.CreateButtonSizer(wx.OK | wx.CANCEL), flag=wx.ALL, border=8)
			dialog.SetSizerAndFit(sizer)
			spin.SetFocus()
			if dialog.ShowModal() != wx.ID_OK or spin.GetValue() == current:
				return False
			value = spin.GetValue()
		control.SetValue(value)
		eventType = wx.EVT_SLIDER if isinstance(control, wx.Slider) else wx.EVT_SPINCTRL
		_fire(control, eventType, value)
	elif entry.kind == "text":
		if not control.IsEditable():
			return False
		style = wx.TextEntryDialogStyle
		if entry.secret:
			style |= wx.TE_PASSWORD
		with wx.TextEntryDialog(parent, entry.label, entry.label, control.GetValue(), style=style) as dialog:
			if dialog.ShowModal() != wx.ID_OK:
				return False
			control.SetValue(dialog.GetValue())
	elif entry.kind == "button":
		_fire(control, wx.EVT_BUTTON)
	return True
