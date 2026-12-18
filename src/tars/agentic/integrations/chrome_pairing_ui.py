"""Opt-in human-only pairing display; never route credentials through clients."""
from __future__ import annotations

import os
import subprocess
import sys
import time
from collections.abc import Callable

from tars.agentic.integrations.cdp_client import CDPError
from tars.agentic.integrations.chrome_pairing_config import configured_pairing_mode

_INSTRUCTIONS = (
    "Private Chrome pairing requires a local human UI or native host. On this Mac, "
    "enable the native host installer once for a trusted loopback-only single-user backend, "
    "or opt in with TARS_CHROME_PAIRING_UI=native for code-free managed pairing; "
    "otherwise "
    "set TARS_CHROME_PAIRING_UI=mac-dialog under the Mac graphical login and restart "
    "the backend; or set it to terminal for an unrecorded interactive backend terminal. "
    "Then explicitly request extension pairing and approve it if prompted. "
    "No pairing code was sent to chat."
)
# Fixed program only in argv. The credential enters osascript exclusively via stdin.
_MAC_DIALOG = r'''
ObjC.import('Foundation');
const data = $.NSFileHandle.fileHandleWithStandardInput.readDataToEndOfFile;
const code = ObjC.unwrap($.NSString.alloc.initWithDataEncoding(data, $.NSUTF8StringEncoding));
const app = Application.currentApplication();
app.includeStandardAdditions = true;
const message = 'Enter this code in TARS for Chrome, then consent to tab sharing or managed origins '
  + 'and optional ordinary fills:\n\n' + code
  + '\n\nExpires two minutes after the pairing request. Do not copy it to chat.';
const result = app.displayDialog(message, {
  withTitle: 'TARS private Chrome pairing', buttons: ['Cancel pairing', 'Done'],
  defaultButton: 'Done', cancelButton: 'Cancel pairing', givingUpAfter: 120
});
if (result.gaveUp) throw new Error('Pairing display expired');
'''


def pairing_ui_mode() -> str:
    """Reject unavailable/private-display configurations before starting a listener."""
    mode = configured_pairing_mode()
    if mode == "native" and sys.platform == "darwin":
        return mode
    if mode == "mac-dialog" and sys.platform == "darwin" and os.path.isfile("/usr/bin/osascript"):
        return mode
    if mode == "terminal" and sys.stdin.isatty() and sys.stdout.isatty():
        return mode
    raise CDPError(_INSTRUCTIONS)


def display_pairing(mode: str, code: str, pending: Callable[[], bool]) -> None:
    """Run on the bridge's UI thread; cancellation/failure is a sanitized error."""
    try:
        if mode == "terminal":
            # Bypass Rich, streaming output, logging and tool-result serialization.
            # Alternate screen removes the display on pairing, disconnect or expiry.
            with open("/dev/tty", "w", encoding="utf-8") as terminal:
                if not terminal.isatty():
                    raise CDPError(_INSTRUCTIONS)
                try:
                    terminal.write(
                        "\x1b[?1049h\x1b[2J\x1b[HPrivate TARS Chrome pairing\n\n"
                        + code
                        + "\n\nEnter in TARS for Chrome; consent to tab sharing or managed origins "
                        "and optional ordinary fills within two minutes.\n"
                        "Do not copy to chat. Request disconnect to cancel.\n"
                    )
                    terminal.flush()
                    while pending():
                        time.sleep(0.25)
                finally:
                    terminal.write("\x1b[2J\x1b[?1049l")
                    terminal.flush()
            return
        process = subprocess.Popen(
            ["/usr/bin/osascript", "-l", "JavaScript", "-e", _MAC_DIALOG],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        try:
            if process.stdin is None:
                raise CDPError("Private pairing display has no input pipe. " + _INSTRUCTIONS)
            process.stdin.write(code.encode("utf-8"))
            process.stdin.close()
            while process.poll() is None and pending():
                time.sleep(0.25)
            if process.poll() is None:
                process.terminate()
            elif process.returncode != 0 and pending():
                raise CDPError("Private pairing dialog cancelled or unavailable. " + _INSTRUCTIONS)
        finally:
            if process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
    except OSError:
        # Do not propagate a helper exception carrying private display input.
        raise CDPError("Private pairing display failed. " + _INSTRUCTIONS) from None
