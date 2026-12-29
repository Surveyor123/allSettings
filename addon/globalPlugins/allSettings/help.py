"""Read the user guide section that F1 would open for a settings control."""

import html
import re

import wx
from gui import contextHelp
from logHandler import log

_cache = {}


def helpIdFor(window):
	"""Send the control a help event, as F1 does, and catch the ID instead of opening a browser."""
	found = []
	original = contextHelp.showHelp
	contextHelp.showHelp = found.append
	try:
		event = wx.HelpEvent(wx.EVT_HELP.typeId, window.GetId())
		event.SetEventObject(window)
		window.GetEventHandler().ProcessEvent(event)
	finally:
		contextHelp.showHelp = original
	return found[0] if found else ""


def extractSection(page, helpId):
	"""Return the heading with this ID and its text.

	The text ends at the next heading. A heading with no text of its own, such as
	most settings categories, gets all of its subsections instead.
	"""
	start = re.search(rf'<h([1-6])\b[^>]*\bid="{re.escape(helpId)}"', page)
	if not start:
		return ""
	rest = page[start.start() :]
	text = _toText(_cutAt(rest, "[1-6]"))
	if "\n" not in text:
		text = _toText(_cutAt(rest, f"[1-{start[1]}]"))
	return text


def _cutAt(rest, levels):
	end = re.search(rf"<h{levels}\b", rest[3:])
	return rest[: end.start() + 3] if end else rest


def _toText(rest):
	rest = re.sub(r"\s+", " ", rest)
	rest = re.sub(r"<li\b[^>]*>", "\n- ", rest)
	rest = re.sub(r"</(h[1-6]|p|ul|ol|tr|table)>|<br\s*/?>", "\n", rest)
	rest = re.sub(r"</t[dh]>", "  ", rest)
	text = html.unescape(re.sub(r"<[^>]+>", "", rest))
	lines = (line.strip() for line in text.splitlines())
	return "\n".join(line for line in lines if line)


def sectionFor(helpId):
	"""Return the user guide text for a help ID, or an empty string."""
	try:
		import documentationUtils

		path = documentationUtils.getDocFilePath("userGuide.html")
		if not helpId or not path:
			return ""
		if path not in _cache:
			with open(path, encoding="utf-8") as guide:
				_cache[path] = guide.read()
		return extractSection(_cache[path], helpId)
	except Exception:
		log.exception("Could not read the help for a setting")
		return ""


def helpText(window):
	return sectionFor(helpIdFor(window))
