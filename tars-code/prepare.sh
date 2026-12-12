#!/usr/bin/env bash
# Generate the TARS editor source tree in tars-code/vscode:
#   1. fetch Code - OSS at the commit pinned in upstream.conf
#   2. remove the paths listed in dropped-paths.txt
#   3. apply patches/*.patch in order
#   4. copy overlay/ (TARS-owned files) and the TARS LICENSE/NOTICE on top
#
# The result is staged in tars-code/vscode's own git index, so inside that
# folder `git diff --cached` shows every TARS change against upstream and
# `git diff` shows local edits that are not yet in patches/ or overlay/.
# Re-running is safe: files whose content is already correct are not
# rewritten, so build outputs stay valid. node_modules and other ignored
# build outputs are kept. It stops if tracked files have local edits unless
# TARS_DISCARD_LOCAL_EDITS=1.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
VSCODE_DIR="$SCRIPT_DIR/vscode"
PATCH_DIR="$SCRIPT_DIR/patches"
OVERLAY_DIR="$SCRIPT_DIR/overlay"
DROP_LIST="$SCRIPT_DIR/dropped-paths.txt"

UPSTREAM_REPO="$(git config -f "$SCRIPT_DIR/upstream.conf" upstream.repository)"
UPSTREAM_COMMIT="$(git config -f "$SCRIPT_DIR/upstream.conf" upstream.commit)"

vgit() {
  git -C "$VSCODE_DIR" -c core.autocrlf=false -c core.safecrlf=false "$@"
}

if [ ! -d "$VSCODE_DIR/.git" ]; then
  if [ -e "$VSCODE_DIR" ] && [ -n "$(ls -A "$VSCODE_DIR")" ]; then
    echo "ERROR: $VSCODE_DIR exists but is not a generated tree. Move it away and retry."
    exit 1
  fi
  mkdir -p "$VSCODE_DIR"
  git init -q "$VSCODE_DIR"
fi

if ! vgit cat-file -e "$UPSTREAM_COMMIT^{commit}" 2>/dev/null; then
  echo "==> Fetching Code - OSS $UPSTREAM_COMMIT..."
  vgit fetch --depth 1 --no-tags "$UPSTREAM_REPO" "$UPSTREAM_COMMIT"
fi
vgit update-ref --no-deref HEAD "$UPSTREAM_COMMIT"

# Regenerating overwrites tracked files, so stop if any were edited in place.
# Compare with the last completed generation, so a run that failed halfway
# (index already rewritten) is not mistaken for local edits.
generated_ref=refs/tars/generated
generated_tree=""
if vgit rev-parse -q --verify "$generated_ref" >/dev/null; then
  generated_tree="$generated_ref"
fi
if [ "${TARS_DISCARD_LOCAL_EDITS:-}" != "1" ] && ! vgit diff --quiet ${generated_tree:+"$generated_tree"} --; then
  echo "ERROR: tars-code/vscode has local edits that are not in patches/ or overlay/:"
  vgit diff --stat ${generated_tree:+"$generated_tree"} -- | tail -n 20
  echo "Carry them back (see tars-code/README.md), or rerun with"
  echo "TARS_DISCARD_LOCAL_EDITS=1 to discard them and regenerate."
  exit 1
fi

echo "==> Generating tars-code/vscode..."
# Reset the index to upstream without touching the working tree.
vgit read-tree "$UPSTREAM_COMMIT"

drop_paths="$VSCODE_DIR/.git/tars-dropped-paths"
grep -v -e '^#' -e '^[[:space:]]*$' "$DROP_LIST" > "$drop_paths"
vgit --literal-pathspecs rm -r -q --cached --pathspec-from-file="$drop_paths"
while IFS= read -r path; do
  rm -rf "${VSCODE_DIR:?}/$path"
done < "$drop_paths"

for patch in "$PATCH_DIR"/*.patch; do
  vgit apply --cached --whitespace=nowarn "$patch"
done

overlay_files="$VSCODE_DIR/.git/tars-overlay-files"
(cd "$OVERLAY_DIR" && find . -type f ! -name .DS_Store | sed 's|^\./||' | LC_ALL=C sort) > "$overlay_files"
while IFS= read -r path; do
  if ! cmp -s "$OVERLAY_DIR/$path" "$VSCODE_DIR/$path"; then
    mkdir -p "$(dirname "$VSCODE_DIR/$path")"
    cp "$OVERLAY_DIR/$path" "$VSCODE_DIR/$path"
  fi
done < "$overlay_files"
# TARS's own license and notice ship in the app (patch 19 adds them to the packaged files).
# Not under licenses/: the Windows installer expects per-language RTFs whenever that folder exists.
for pair in LICENSE:TARS-LICENSE.txt NOTICE:TARS-NOTICE.txt; do
  src="$SCRIPT_DIR/../${pair%%:*}" path="${pair#*:}"
  if ! cmp -s "$src" "$VSCODE_DIR/$path"; then
    mkdir -p "$(dirname "$VSCODE_DIR/$path")"
    cp "$src" "$VSCODE_DIR/$path"
  fi
  echo "$path" >> "$overlay_files"
done
vgit --literal-pathspecs add -f --pathspec-from-file="$overlay_files"

# Write patched and upstream files whose working-tree content differs.
vgit update-index -q --refresh
vgit checkout -- .
vgit update-ref "$generated_ref" "$(vgit write-tree)"

stale="$(vgit ls-files --others --exclude-standard)"
if [ -n "$stale" ]; then
  echo "WARNING: untracked files in tars-code/vscode are not part of the generated tree:"
  echo "$stale"
fi
echo "==> tars-code/vscode is ready (Code - OSS ${UPSTREAM_COMMIT:0:12} + $(find "$PATCH_DIR" -name '*.patch' | wc -l | tr -d ' ') patches)."
