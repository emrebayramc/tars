// Puts the TARS server and its own Python in backend/, which release packages carry. Needs uv (https://docs.astral.sh/uv/).
const { execFileSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const PYTHON = '3.12';
const repository = path.join(__dirname, '..', '..');
const target = path.join(__dirname, '..', 'backend');
const work = fs.mkdtempSync(path.join(os.tmpdir(), 'tars-backend-'));
const run = (command, ...args) => execFileSync(command, args, { cwd: repository, stdio: 'inherit' });
const windows = process.platform === 'win32';

try {
  run('uv', 'python', 'install', PYTHON, '--install-dir', work, '--no-bin');
  // uv also makes a link without the patch version.
  const installed = fs.readdirSync(work, { withFileTypes: true }).find(entry => entry.isDirectory() && entry.name.startsWith('cpython-'));
  fs.rmSync(target, { recursive: true, force: true });
  fs.cpSync(path.join(work, installed.name), target, { recursive: true, verbatimSymlinks: true });

  const python = windows ? path.join(target, 'python.exe') : path.join(target, 'bin', 'python3');
  const requirements = path.join(work, 'requirements.txt');
  run('uv', 'export', '--frozen', '--no-dev', '--extra', 'anthropic', '--no-emit-project', '--quiet', '--output-file', requirements);
  const install = ['pip', 'install', '--python', python, '--break-system-packages', '--link-mode', 'copy'];
  run('uv', ...install, '--require-hashes', '--requirement', requirements);
  run('uv', ...install, '--no-deps', '.');

  const library = windows ? path.join(target, 'Lib') : path.join(target, 'lib', `python${PYTHON}`);
  const remove = (folder, pattern) => {
    for (const name of fs.existsSync(folder) ? fs.readdirSync(folder) : []) {
      if (pattern.test(name)) fs.rmSync(path.join(folder, name), { recursive: true, force: true });
    }
  };
  // Commands start with the path of the Python that installed them, so they would not work in the app.
  if (windows) remove(target, /^(Scripts|include|libs|tcl)$/);
  else {
    remove(path.join(target, 'bin'), /^(?!python3(\.\d+)?$)/);
    remove(target, /^(include|share)$/);
    remove(path.join(target, 'lib'), /^(lib)?(tcl|tk|itcl|thread)\d|^pkgconfig$/);
  }
  remove(library, /^(test|idlelib|tkinter|turtledemo|ensurepip|lib2to3)$/);
  remove(windows ? path.join(target, 'DLLs') : path.join(library, 'lib-dynload'), /^(_tkinter|tcl|tk)/);
  remove(path.join(library, 'site-packages'), /^pip(-|$)/);
  // The app does not write into itself, so compile now, without file times that a package can change.
  run(python, '-I', '-m', 'compileall', '-q', '-f', '-j', '0', '--invalidation-mode', 'unchecked-hash', library);
  run(python, '-I', '-B', '-m', 'tars.cli', 'version');
} finally {
  fs.rmSync(work, { recursive: true, force: true });
}
