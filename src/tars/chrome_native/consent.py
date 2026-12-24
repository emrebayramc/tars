"""Native Mac consent, with fixed code in argv and scoped metadata only on stdin."""
from __future__ import annotations

import subprocess

from .protocol import NativeError, encode

_DIALOG = r'''
ObjC.import('Foundation');
const data = $.NSFileHandle.fileHandleWithStandardInput.readDataToEndOfFile;
const text = ObjC.unwrap($.NSString.alloc.initWithDataEncoding(data, $.NSUTF8StringEncoding));
const scope = JSON.parse(text);
const app = Application.currentApplication();
app.includeStandardAdditions = true;
const message = 'Remember this Chrome profile for automatic connection to authorized local TARS sessions?'
  + '\n\nExact extension ID:\n' + scope.extensionId
  + '\n\nAll HTTPS websites (default port 443, no credentials)'
  + '\n\nAuto-run clicks, typing, Enter and navigation without prompts: '
  + (scope.autoActions ? 'ALLOW' : 'DO NOT ALLOW')
  + '\n\nSensitive actions and fields remain blocked. TARS tool policy still applies.'
  + '\nUse Forget in the extension to remove this remembered consent.';
const result = app.displayDialog(message, {
  withTitle: 'TARS Chrome device consent', buttons: ['Cancel', 'Remember connection'],
  defaultButton: 'Cancel', cancelButton: 'Cancel', givingUpAfter: 120
});
if (result.gaveUp || result.buttonReturned !== 'Remember connection') {
  throw new Error('Consent not granted');
}
'allowed';
'''


def confirm(extension: str, scope: str, auto_actions: bool) -> None:
    try:
        result = subprocess.run(
            ["/usr/bin/osascript", "-l", "JavaScript", "-e", _DIALOG],
            input=encode({"extensionId": extension, "scope": scope, "autoActions": auto_actions}),
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=125, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise NativeError("Native Mac confirmation is unavailable or expired.") from None
    if result.returncode != 0 or result.stdout.strip() != b"allowed":
        raise NativeError("Native Mac confirmation was cancelled or unavailable.")
