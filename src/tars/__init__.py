import sys as _sys

_sys.set_int_max_str_digits(0)

# TARS_BUILD is a date-stamped build identifier shared between the Python
# server and the desktop app.  It must match the version in
# tars-code/package.json; the app reads it from /api/health and tells the user
# when the server is newer than the app.
TARS_BUILD = "0.2.10"
