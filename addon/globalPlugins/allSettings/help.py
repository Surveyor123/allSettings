"""Read the user guide section that F1 would open for a settings control."""

import html
import os
import re
import sys

import addonHandler
import wx
from gui import contextHelp
from logHandler import log

_cache = {}

addonHandler.initTranslation()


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


def addonFor(cls):
	"""Return the add-on that defines a settings panel class, or None for NVDA's own."""
	try:
		source = getattr(sys.modules.get(cls.__module__), "__file__", None)
		if not source:
			return None
		source = os.path.normcase(os.path.abspath(source))
		for addon in addonHandler.getRunningAddons():
			if source.startswith(os.path.normcase(os.path.abspath(addon.path)) + os.sep):
				return addon
	except Exception:
		log.exception("Could not find the add-on of a settings panel")
	return None


def _cleanLabel(label):
	"""Normalize a label for comparison: no mnemonic, unit, hint or punctuation."""
	label = re.sub(r"&(?!\s)", "", label)
	label = re.sub(r"\s*\([^)]*\)", "", label)
	return label.strip(" .:").casefold()


def addonSection(page, names):
	"""Return the part of an add-on's documentation about a setting.

	names are the spellings of one label. In order of preference: a section whose
	heading is the label, a paragraph that defines it as a term, a section whose
	heading mentions it, and the paragraphs that mention it under one heading.
	Without a match, the result is empty.
	"""
	body = re.search(r"<body\b[^>]*>(.*)</body>", page, re.S)
	page = body[1] if body else page
	# Ignore short words, which would match anything.
	names = [name for name in map(_cleanLabel, names) if len(name) >= 4]
	if not names:
		return ""
	alternatives = "|".join(map(re.escape, names))
	# Only the start must be a word boundary, as some languages add suffixes.
	mention = re.compile(rf"(?<!\w)(?:{alternatives})")
	term = re.compile(rf"(?:{alternatives})\s*(?:\([^)]*\)\s*)?(?:[:\u2013\u2014]|-\s|$)")

	headings = list(re.finditer(r"<h([1-6])\b[^>]*>.*?</h\1>", page, re.S))

	def section(number):
		level = int(headings[number][1])
		end = next((h.start() for h in headings[number + 1 :] if int(h[1]) <= level), len(page))
		return _toText(page[headings[number].start() : end])

	# Headings may be numbered, as in "2.1. Recording format".
	titles = [re.sub(r"^[\d.]+\s+", "", _toText(h[0]).casefold()) for h in headings]
	for number, title in enumerate(titles):
		if _cleanLabel(title) in names:
			return section(number)

	mentions = ""
	for number, start in enumerate([None, *headings]):
		begin = start.end() if start else 0
		end = headings[number].start() if number < len(headings) else len(page)
		blocks = re.findall(r"<(p|li|tr)\b[^>]*>(.*?)</\1>", page[begin:end], re.S)
		texts = [_toText(block) for _tag, block in blocks]
		title = [_toText(start[0])] if start else []
		for text in texts:
			# A list item's text starts with the "- " that marks it.
			if term.match(text.casefold().removeprefix("- ")):
				return "\n".join([*title, text])
		found = [text for text in texts if mention.search(text.casefold())]
		if found and not mentions:
			mentions = "\n".join([*title, *found])

	for number, title in enumerate(titles):
		if mention.search(title):
			return section(number)
	return mentions


def originalNames(addon, label):
	"""Return the untranslated texts of a label, from the add-on's own translation.

	An add-on's documentation is often only in English, whatever NVDA's language.
	"""
	try:
		catalog = getattr(addon.getTranslationsInstance(), "_catalog", {})
		wanted = _cleanLabel(label)
		return [
			# A message with a context is stored as "context\x04message".
			original.split("\x04")[-1]
			for original, translated in catalog.items()
			if isinstance(original, str) and original and _cleanLabel(translated) == wanted
		]
	except Exception:
		log.exception("Could not read the translations of an add-on")
		return []


def addonHelp(addon, labels):
	"""Return help for an add-on's setting: the matching part of its
	documentation, else all of it, else the add-on's description."""
	try:
		path = addon.getDocFilePath()
		if path and os.path.isfile(path):
			if path not in _cache:
				with open(path, encoding="utf-8", errors="replace") as doc:
					_cache[path] = doc.read()
			body = re.search(r"<body\b[^>]*>(.*)</body>", _cache[path], re.S)
			matches = (
				addonSection(_cache[path], [label, *originalNames(addon, label)]) for label in labels
			)
			text = next(filter(None, matches), "") or _toText(body[1] if body else _cache[path])
		else:
			text = addon.manifest.get("description") or ""
		if not text:
			return ""
		# Translators: Heading of help that comes from an add-on. {addon} is its name.
		heading = _("Help from {addon}:").format(addon=addon.manifest["summary"])
		return f"{heading}\n{text}"
	except Exception:
		log.exception("Could not read the documentation of an add-on")
		return ""
