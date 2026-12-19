import sys as _sys

_sys.set_int_max_str_digits(0)

# TARS_BUILD is a date-stamped build identifier shared between the Python
# server and the VS Code extension.  Both sides embed this constant; the
# extension reads it from /api/health on activation and warns the user when
# the two values diverge (server deployed from a different commit than the
# locally compiled extension).
TARS_BUILD = "0.2.10"
