"""NOVA's hands on the laptop (ADR 0047): look at the window in front, click, type, scroll.

Runs inside NOVA Link, only for a job Manav asked for ("Nova, find the cheapest flight on
that page"): the hub sends one small step at a time and this side does it. Looking uses
Windows' own accessibility interface (the names and places of buttons, links, boxes and text,
what a screen reader gets), so there is no screenshot and nothing to install.

What is risky is decided HERE, from what is really on the screen, not by the hub or by
Claude, so neither a wrong guess nor a web page that says "click Send" gets past it:

  * never: password, card, PIN and code boxes; terminals, password managers, Windows
    security and the Claude app; banks and payment sites (not even looked at);
  * asked about first ("Nova, confirm"): anything that sends, posts, buys, books, deletes,
    accepts, signs in, installs or saves; pressing Enter anywhere but a search box; a button
    with no name;
  * done: the rest (links, tabs, menus, search boxes, filling in a field, scrolling).

He is always stronger: a key, a click or a real mouse movement from him ends the job.
"""
from __future__ import annotations

import base64
import json
import re
import threading
import time
from typing import Any, Callable

from nova.log import get_logger

_log = get_logger("hands")

BROWSERS = frozenset({"brave.exe", "chrome.exe", "msedge.exe", "firefox.exe", "opera.exe", "vivaldi.exe"})
NEVER_APPS = frozenset({
    "windowsterminal.exe", "cmd.exe", "powershell.exe", "pwsh.exe", "powershell_ise.exe", "conhost.exe", "wsl.exe",
    "putty.exe", "code.exe", "cursor.exe", "regedit.exe", "mmc.exe", "taskmgr.exe", "consent.exe",
    "credentialuibroker.exe", "logonui.exe", "lockapp.exe", "securityhealthsystray.exe", "claude.exe", "1password.exe",
    "bitwarden.exe", "keepass.exe", "keepassxc.exe", "lastpass.exe", "dashlane.exe", "protonpass.exe"})
MONEY = re.compile(r"(?i)(?:\b|_)(?:\w*bank\w*|chase|paypal|venmo|zelle|cash ?app|wise|robinhood|coinbase|binance|kraken|"
                   r"fidelity|schwab|vanguard|etrade|webull|capital ?one|american ?express|amex|discovercard|"
                   r"wells ?fargo|citi|citibank|credit karma|stripe|irs|bitwarden|1password|lastpass|dashlane)(?:\b|_)")
NEVER_FIELD = re.compile(r"(?i)\b(?:pass ?word|passcode|passphrase|pin|cvv|cvc|security code|card ?(?:number|no)|"
                         r"credit card|debit card|expir\w*|ssn|social security|routing|account number|iban|passport|"
                         r"one.?time|otp|2fa|verification code|authenticat\w* code|secret|api key|token)\b")
ASK = re.compile(r"(?i)\b(?:send|submit|post|publish|share|tweet|reply|comment|buy|purchase|pay|payment|order|checkout|"
                 r"check out|place|book|reserve|subscribe|unsubscribe|upgrade|renew|donate|transfer|delete|remove|discard|"
                 r"erase|trash|clear|empty|reset|cancel (?:order|subscription|booking|reservation|plan)|uninstall|install|"
                 r"download|run|confirm|accept|agree|allow|authori[sz]e|approve|grant|enable|disable|turn (?:on|off)|"
                 r"sign ?(?:in|up|out)|log ?(?:in|out|on|off)|register|create account|join|apply|save|overwrite|replace|"
                 r"yes|ok|okay|finish|done|call|follow|invite|enrol+|drop|withdraw|block|report|merge|deploy)\b")
SEARCH = re.compile(r"(?i)\b(?:search|find|filter|look up)\b")
ADDRESS = re.compile(r"(?i)\b(?:address and search bar|address bar|search or enter (?:web )?address|omnibox)\b")
KEYS = {"escape": "esc", "esc": "esc", "tab": "tab", "page down": "page down", "page up": "page up", "home": "home",
        "end": "end", "up": "up", "down": "down", "left": "left", "right": "right", "back": "alt+left",
        "next tab": "ctrl+tab", "find": "ctrl+f"}
CLICKABLE = frozenset({"Button", "Hyperlink", "Edit", "ComboBox", "CheckBox", "RadioButton", "TabItem", "MenuItem",
                       "ListItem", "TreeItem", "SplitButton", "DataItem", "Document", "Slider"})
FIELDS = frozenset({"Edit", "ComboBox", "Document"})
MAX_ITEMS, MAX_TEXT, MAX_NAME, MAX_TYPED = 160, 5000, 110, 4000
STALE_S = 6.0          # an older look is checked again before acting on it
NUDGE_PX = 40          # a desk bump is not him taking over

#: constant script: the window's handle is the only input, and only names, kinds and places come back
LOOK = r"""
try {
  $ab = [AppDomain]::CurrentDomain.DefineDynamicAssembly((New-Object Reflection.AssemblyName 'NovaDpi'), 'Run')
  $tb = $ab.DefineDynamicModule('NovaDpi').DefineType('NovaDpi', 'Public')
  $m = $tb.DefinePInvokeMethod('SetProcessDpiAwarenessContext', 'user32.dll', 'Public,Static,PinvokeImpl', 'Standard', [bool], @([IntPtr]), 'Winapi', 'Unicode')
  $m.SetImplementationFlags('PreserveSig')
  [void]$tb.CreateType()::SetProcessDpiAwarenessContext([IntPtr](-4))
} catch { }
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$A = [System.Windows.Automation.AutomationElement]
$valueProp = [System.Windows.Automation.ValuePattern]::ValueProperty
$cr = New-Object System.Windows.Automation.CacheRequest
foreach ($p in $A::NameProperty, $A::ControlTypeProperty, $A::BoundingRectangleProperty, $A::IsOffscreenProperty, $A::IsPasswordProperty, $A::IsEnabledProperty, $valueProp) { $cr.Add($p) }
$cr.AutomationElementMode = 'None'
$w = $A::FromHandle([IntPtr][int64]$NovaArgs.hwnd)
$wr = $w.Current.BoundingRectangle
$scope = $cr.Activate()
try { $all = $w.FindAll('Descendants', [System.Windows.Automation.Condition]::TrueCondition) } finally { $scope.Dispose() }
$out = New-Object System.Collections.Generic.List[object]
$n = 0
foreach ($e in $all) {
  if (++$n -gt 4000 -or $out.Count -ge 700) { break }
  $c = $e.Cached
  $r = $c.BoundingRectangle
  if ($c.IsOffscreen -or $r.IsEmpty -or $r.Width -lt 3 -or $r.Height -lt 3) { continue }
  $box = [System.Windows.Rect]::Intersect($r, $wr)
  if ($box.IsEmpty -or $box.Width -lt 3 -or $box.Height -lt 3) { continue }
  $t = $c.ControlType.ProgrammaticName.Substring(12)
  if ($t -in 'Pane', 'Group', 'Image', 'ToolTip', 'Window', 'TitleBar', 'ScrollBar', 'Thumb', 'Separator', 'Custom') { continue }
  $val = ''
  if (-not $c.IsPassword -and $t -in 'Edit', 'ComboBox') { $val = [string]$e.GetCachedPropertyValue($valueProp) }
  $name = [string]$c.Name
  if ($name.Length -gt 400) { $name = $name.Substring(0, 400) }
  if ($val.Length -gt 200) { $val = $val.Substring(0, 200) }
  $out.Add(@($t, $name, $val, [int]$box.X, [int]$box.Y, [int]$box.Width, [int]$box.Height, [int]$c.IsPassword, [int]$c.IsEnabled))
}
$j = ConvertTo-Json -InputObject $out -Compress -Depth 3
[Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($j))
"""


def host_of(address: str) -> str:
    m = re.match(r"(?i)\s*(?:https?://)?(?:www\.)?([a-z0-9.-]+\.[a-z]{2,})(?:[:/?#]|\s*$)", address or "")
    return m.group(1).lower() if m else ""


def off_limits(exe: str, title: str, address: str = "") -> str:
    """Why this window is not NOVA's to touch or read, or ""."""
    if (exe or "").lower() in NEVER_APPS:
        return "I stay out of terminals, password managers, code editors and security windows."
    where = host_of(address).replace(".", " ") if (exe or "").lower() in BROWSERS and host_of(address) else title or ""
    if MONEY.search(where):
        return "I stay out of banking, payment and password sites. That one is yours."
    return ""


def risk(op: str, item: dict[str, Any] | None, text: str = "", key: str = "") -> tuple[str, str]:
    """("ok" | "ask" | "never", what it is in words) for one step."""
    name = (item or {}).get("name", "")
    kind = (item or {}).get("type", "")
    if item is not None and (item.get("password") or (kind in FIELDS and NEVER_FIELD.search(name))):
        return "never", "that box is for a password, card or code, and those are only ever typed by you"
    if op == "type":
        if kind not in FIELDS:
            return "never", "that isn't something to type in"
        if ADDRESS.search(name):
            return "never", "use open_site to go to a page"
        if re.search(r"\b(?:\d[ -]?){13,19}\b|\b\d{3}-\d{2}-\d{4}\b", text):
            return "never", "that looks like a card or ID number, and those are only ever typed by you"
        return "ok", ""
    if op == "enter":
        if item is not None and SEARCH.search(name) and not ADDRESS.search(name):
            return "ok", ""
        return "ask", f"press Enter in {name or 'that box'}"
    if op == "key":
        return ("ok", "") if key in KEYS else ("never", "that key isn't one I use")
    if op == "click":
        if not name.strip():
            return ("ok", "") if kind in FIELDS else ("ask", "click a button that has no name")
        if kind in FIELDS or kind == "TabItem":
            return "ok", ""
        if kind == "Hyperlink" and len(name.split()) > 4:
            return "ok", ""               # "How to delete a page in Word" is a page to read, not a delete button
        return ("ask", f"click {name}") if ASK.search(name) else ("ok", "")
    return "ok", ""


def read(raw: list[Any]) -> tuple[list[dict[str, Any]], str, str]:
    """(things to click or type in, the text on show, the browser's address) from the look script's rows."""
    items, text, address, seen = [], [], "", set()
    for row in raw:
        try:
            kind, name, value, x, y, w, h, password, enabled = row
        except (TypeError, ValueError):
            continue
        name = " ".join(str(name or "").split())
        if kind == "Text" or (kind == "Document" and name):
            if name and name not in seen:
                seen.add(name)
                text.append(name)
            if kind == "Text":
                continue
        if kind not in CLICKABLE or not enabled:
            continue
        if kind == "Edit" and ADDRESS.search(name):
            address = str(value or "")
        if not name and kind not in FIELDS and kind != "Button":
            continue
        seen.add(name)
        if len(items) < MAX_ITEMS:
            items.append({"type": kind, "name": name[:MAX_NAME], "value": "" if password else str(value or "")[:120],
                          "password": bool(password), "at": [int(x), int(y), int(w), int(h)]})
    for n, item in enumerate(items, 1):
        item["n"] = n
    return items, "\n".join(text)[:MAX_TEXT], address


class _Windows:
    """The few things this needs from Windows (tests use a stand-in)."""

    def front(self) -> tuple[int, str, str] | None:
        from nova.skills.windows_apps import _foreground_window

        w = _foreground_window()
        return (w.hwnd, w.exe, w.title) if w is not None else None

    def look(self, hwnd: int) -> list[Any]:
        from nova.system import winops

        out = winops.powershell(LOOK, timeout=15.0, hwnd=str(int(hwnd)))
        got = json.loads(base64.b64decode(out).decode("utf-8"))
        return got if isinstance(got, list) else []

    def cursor(self) -> tuple[int, int]:
        import win32api

        return tuple(win32api.GetCursorPos())

    def last_input(self) -> int:
        import win32api

        return win32api.GetLastInputInfo()

    def tick(self) -> int:
        import win32api

        return win32api.GetTickCount()

    def held(self) -> bool:
        import win32api

        return any(win32api.GetAsyncKeyState(k) & 0x8000 for k in (0x10, 0x11, 0x12, 0x5B, 0x5C))

    def click(self, x: int, y: int) -> None:
        import win32api
        import win32con

        win32api.SetCursorPos((x, y))
        time.sleep(0.06)
        win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
        time.sleep(0.03)
        win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)

    def wheel(self, x: int, y: int, clicks: int) -> None:
        import win32api
        import win32con

        win32api.SetCursorPos((x, y))
        for _ in range(abs(clicks)):
            win32api.mouse_event(win32con.MOUSEEVENTF_WHEEL, 0, 0, 120 if clicks > 0 else -120, 0)
            time.sleep(0.02)

    def press(self, keys: str) -> None:
        import keyboard

        keyboard.send(keys)

    def write(self, text: str) -> None:
        import keyboard

        keyboard.write(text, delay=0.004)


class Hands:
    def __init__(self, windows: Any = None, *, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self._w = windows or _Windows()
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._seen: dict[str, Any] | None = None       # the last look: window, things, when
        self._mine = 0                                 # Windows' clock at NOVA's last key or click
        self._left_at: tuple[int, int] | None = None   # where NOVA left the mouse
        self._typed_in: dict[str, Any] | None = None
        self._typed_text, self._typed_hwnd = "", 0

    # --- is he using it? ---------------------------------------------------------------

    def _mark(self) -> None:
        self._mine = self._w.tick()
        self._left_at = self._w.cursor()

    def _his(self) -> bool:
        """A key, a click or a real mouse movement since NOVA's own last one."""
        if self._w.held():
            return True
        if self._w.last_input() <= self._mine + 60:
            return False
        x, y = self._w.cursor()
        lx, ly = self._left_at or (x, y)
        moved = max(abs(x - lx), abs(y - ly))
        return moved == 0 or moved > NUDGE_PX      # not moved at all: it was a key or a click

    # --- one step ------------------------------------------------------------------------

    def step(self, params: Any) -> dict[str, Any]:
        """One step from the hub: {"op": ...}. Always answers with a dict, never raises."""
        params = params if isinstance(params, dict) else {}
        op = params.get("op")
        with self._lock:
            try:
                if op == "start":            # a job begins (or goes on after he answered a question)
                    self._mark()
                    return {"ok": True}
                if self._his():
                    return {"ok": False, "stopped": True, "why": "he is using the laptop"}
                if op == "look":
                    return self._look()
                if op in ("click", "type", "enter", "key", "scroll"):
                    return self._act(op, params)
                return {"ok": False, "why": "I don't know that step"}
            except Exception as exc:  # noqa: BLE001 -- a window closing mid-step, an app that won't say what it shows
                _log.warning("hands %s failed (%s)", op, type(exc).__name__)
                return {"ok": False, "why": "the window changed or won't let me see it"}

    def _front(self) -> tuple[int, str, str]:
        front = self._w.front()
        if front is None:
            raise RuntimeError("no window")
        return front

    def _look(self) -> dict[str, Any]:
        hwnd, exe, title = self._front()
        no = off_limits(exe, title)
        if no and exe.lower() not in BROWSERS:
            return {"ok": False, "never": True, "why": no}
        items, text, address = read(self._w.look(hwnd))
        if exe.lower() in BROWSERS and len(items) < 25:      # a browser wakes its page up on the first look
            self._sleep(0.6)
            items, text, address = read(self._w.look(hwnd))
        no = off_limits(exe, title, address)
        if no:
            self._seen = None
            return {"ok": False, "never": True, "why": no}
        self._seen = {"hwnd": hwnd, "exe": exe, "items": items, "at": self._clock()}
        return {"ok": True, "app": exe.removesuffix(".exe"), "title": title[:160], "site": host_of(address), "text": text,
                "items": [{"n": i["n"], "type": i["type"], "name": i["name"], "value": i["value"]} for i in items]}

    def _same(self, item: dict[str, Any]) -> dict[str, Any] | None:
        """The same thing on a fresh look (it may have moved a little), or None."""
        hwnd, exe, _title = self._front()
        items, _text, address = read(self._w.look(hwnd))
        if off_limits(exe, _title, address):
            return None
        near = [i for i in items if i["type"] == item["type"] and i["name"] == item["name"]
                and abs(i["at"][0] - item["at"][0]) < 200 and abs(i["at"][1] - item["at"][1]) < 200]
        return min(near, key=lambda i: abs(i["at"][0] - item["at"][0]) + abs(i["at"][1] - item["at"][1]), default=None)

    def _act(self, op: str, params: dict[str, Any]) -> dict[str, Any]:
        seen = self._seen
        if seen is None:
            return {"ok": False, "why": "look first"}
        hwnd, _exe, _title = self._front()
        if hwnd != seen["hwnd"]:
            return {"ok": False, "why": "a different window is in front now; look again"}
        item = None
        if op in ("click", "type"):
            item = next((i for i in seen["items"] if i["n"] == params.get("n")), None)
            if item is None:
                return {"ok": False, "why": "there's nothing with that number; look again"}
        elif op == "enter":
            item = self._typed_in
        text = str(params.get("text", ""))[:MAX_TYPED]
        key = str(params.get("key", "")).lower().strip()
        level, what = risk(op, item, text, key)
        if level == "never":
            return {"ok": False, "never": True, "why": what}
        if level == "ask" and params.get("approved") != what:     # he approves this exact thing, not "a click"
            # the message itself goes with the question: he should hear what he is sending, not a button's name
            about = self._typed_text if self._typed_in is not None and hwnd == self._typed_hwnd else ""
            return {"ok": False, "ask": what, "app": seen["exe"].removesuffix(".exe"), "about": about[:300]}
        if item is not None and (level == "ask" or self._clock() - seen["at"] > STALE_S):
            item = self._same(item)
            if item is None:
                return {"ok": False, "why": "it isn't there any more; look again"}
        if op in ("click", "type"):
            x, y, w, h = item["at"]
            self._w.click(x + w // 2, y + h // 2)
            if op == "type":
                self._sleep(0.15)
                if params.get("replace", True) is not False and item["value"]:
                    self._w.press("ctrl+a")
                for n, line in enumerate(text.replace("\r", "").split("\n")):
                    if n:
                        self._w.press("shift+enter")      # a new line, never "send"
                    if line:
                        self._w.write(line)
                self._typed_in, self._typed_text, self._typed_hwnd = item, text, hwnd
        elif op == "enter":
            self._w.press("enter")
        elif op == "key":
            self._w.press(KEYS[key])
        elif op == "scroll":
            boxes = [i["at"] for i in seen["items"]] or [[100, 100, 10, 10]]
            mid = sorted(boxes, key=lambda b: b[1])[len(boxes) // 2]
            self._w.wheel(mid[0] + mid[2] // 2, mid[1] + mid[3] // 2, 6 if params.get("up") is True else -6)
        self._sleep(0.05)
        self._mark()
        return {"ok": True}
