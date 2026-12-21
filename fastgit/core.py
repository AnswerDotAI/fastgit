r"""Fast, thin Python wrapper around the `git` CLI with synchronous and asynchronous clients.

Call any `git` subcommand as a method on `Git` (`_` translates to `-`, short keyword flags become `-k v`, long flags become `--key=v`, `True` emits a bare flag, `False` omits it, and `__` passes paths after `--`). Pass `sync=False` for an async client returning awaitables via `asyncio.create_subprocess_exec`.

```{python}
g = Git("~/repo", runner=lambda p, a, pre=None: ("main\n", "", 0))
assert g.current_branch == "main"
```

By default, errors print a terse one-line message and return `None` (pass `raise_exc=True` to raise `subprocess.CalledProcessError`). Read-only query commands where git uses exit code `1` to mean "no" (`diff`, `grep`, `merge-base`, `merge-tree`, `rev-parse`, `config`, `show-ref`, `check-ignore`) succeed by default; override per call with `ok_exit`. Pass `pre` to wrap argv (such as `['sudo', '-u', 'alice']`) or `runner` to replace local subprocess execution.
"""
# - order: 1
# - title: Core API

import asyncio, subprocess
from functools import cache
from subprocess import CalledProcessError
from fastcore.aio import then
from fastcore.utils import *

__all__ = ['Git', 'GitRes', 'callgit', 'acallgit', 'get_top']


class Git:
    "Run `git` subcommands in directory `d`, synchronously or asynchronously (`sync=False`)."

    def __init__(
        self,
        d:str|Path,         # Repository directory passed to `git -C`
        pre:list[str]=None, # Optional argv prefix prepended before `git` (e.g. `['sudo', '-u', 'user']`)
        raise_exc:bool=False, # Raise `CalledProcessError` instead of printing errors and returning `None`?
        sync:bool=True,     # Run synchronously (`True`) or return awaitables via asyncio subprocesses (`False`)?
        runner=None,        # Custom runner `(path, args, pre) -> (stdout, stderr, returncode)` (async when `sync=False`)
    ):
        self.d, self.pre, self.raise_exc, self._sync, self.runner = Path(d), pre, raise_exc, sync, runner

    def __call__(
        self,
        cmd:str,           # `git` subcommand to run (e.g. `'status'`, `'cherry-pick'`)
        *args,             # Positional arguments for `cmd`
        mute_errors:bool=False, # Suppress the printed `ERROR:` line on failure?
        raise_exc:bool=None,    # Raise `CalledProcessError` on failure? (defaults to `self.raise_exc`)
        ok_exit=None,      # Extra accepted exit codes (default: `1` for read-only query commands in `_ok1`)
        **kwargs           # Flags: short keys `-k v`, long `--key=v` (`_` to `-`; `True` bare, `False` omitted); `__` passes paths after `--`
    ):
        "Run `git cmd` in `self.d`, returning a `GitRes` or `None` on failure without `raise_exc` (an awaitable when `sync=False`)."
        argv = _argv(cmd, args, kwargs)
        raise_exc = ifnone(raise_exc, self.raise_exc)
        def error(e):
            if raise_exc: raise e
            if not mute_errors: print(f"ERROR: git {' '.join(map(str, argv))}: {e.stderr.strip()}")
        if not self._sync: return self._arun(argv, ok_exit, error)
        try: return callgit(self.d, *argv, pre=self.pre, ok_exit=ok_exit, runner=self.runner)
        except CalledProcessError as e: error(e)

    async def _arun(self, argv, ok_exit, error):
        try: return await acallgit(self.d, *argv, pre=self.pre, ok_exit=ok_exit, runner=self.runner)
        except CalledProcessError as e: error(e)

    def __getattr__(self, nm):
        if nm.startswith('_'): raise AttributeError(nm)
        return partial(self, nm.replace('_', '-'))

    def top(self):
        "Return the repository top-level path, or `None` if `self.d` is not inside a git worktree."
        return self.rev_parse('--show-toplevel', mute_errors=True, raise_exc=False)

    @property
    def exists(self):
        "Return `True` when `self.d` is inside a git worktree."
        return then(self.top(), lambda r: r is not None)

    @property
    def head_sha(self):
        "Return the full SHA of `HEAD`, or `None` when unborn or not a git repo."
        return self.rev_parse('HEAD', mute_errors=True, raise_exc=False)

    @property
    def last_commit(self):
        "Return the subject line of the latest commit."
        return self.log('-1', pretty='format:%s')

    @property
    def commits(self):
        "Return `--oneline` commit strings, or `[]` when the repo has no commits."
        return then(self.log('--oneline', mute_errors=True, raise_exc=False), lambda r: (r or '').splitlines())

    @property
    def current_branch(self):
        "Return the currently checked-out branch name."
        return self.branch('--show-current')


"""## Low-level command helpers

Use `callgit`, `acallgit`, and `get_top` when calling `git` directly without constructing a `Git` client; all commands return `GitRes`.
"""


class GitRes(str):
    "Git output text for display (combined `stdout + stderr` with trailing newlines stripped), preserving raw `stdout`, `stderr`, and `returncode`."
    def __new__(cls, stdout:str, stderr:str, returncode:int=0):
        self = super().__new__(cls, (stdout + stderr).rstrip('\r\n'))
        self.stdout, self.stderr, self.returncode = stdout, stderr, returncode
        return self

    def __repr__(self): return str(self)


def callgit(
    path:str|Path,  # Directory to run `git -C` in
    *args,          # `git` subcommand and arguments
    uname:str=None, # Deprecated; use `pre`
    pre:list[str]=None, # Optional argv prefix, e.g. a sudo wrapper
    ok_exit=None,   # Extra accepted exit codes (default: `1` for `_ok1` query commands)
    runner=None,    # Custom runner `(path, args, pre) -> (stdout, stderr, returncode)`
) -> GitRes:        # Combined output string carrying raw `stdout`, `stderr`, and `returncode`
    "Run `git` synchronously in `path`, raising `CalledProcessError` on disallowed non-zero exit codes."
    out, err, rc = (runner or _runlocal)(path, list(args), pre=_depr_uname(uname, pre))
    return _gitres(args, out, err, rc, ok_exit)


async def acallgit(
    path:str|Path,  # Directory to run `git -C` in
    *args,          # `git` subcommand and arguments
    uname:str=None, # Deprecated; use `pre`
    pre:list[str]=None, # Optional argv prefix, e.g. a sudo wrapper
    ok_exit=None,   # Extra accepted exit codes (default: `1` for `_ok1` query commands)
    runner=None,    # Custom async runner `async (path, args, pre) -> (stdout, stderr, returncode)`
) -> GitRes:        # Combined output string carrying raw `stdout`, `stderr`, and `returncode`
    "Run `git` asynchronously in `path` via an `asyncio` subprocess."
    out, err, rc = await (runner or _arunlocal)(path, list(args), pre=_depr_uname(uname, pre))
    return _gitres(args, out, err, rc, ok_exit)


def get_top(
    folder:str|Path, # Directory to inspect
    runner=None,     # Optional custom runner passed to `callgit`
) -> GitRes | None:  # Top-level repository path, or `None` if not in a git worktree
    "Return the git repository root for `folder`, or `None` if `folder` is not inside a git worktree."
    try: return callgit(folder, 'rev-parse', '--show-toplevel', runner=runner)
    except CalledProcessError: return None


_ok1 = {'merge-tree', 'merge-base', 'grep', 'check-ignore', 'diff', 'diff-index', 'diff-files', 'diff-tree', 'show-ref', 'config', 'rev-parse'}


def _gitcmd(path, args, pre):
    return [*(pre or ()), 'git', '-C', str(Path(path).expanduser().resolve()), *args]


def _depr_uname(uname, pre):
    assert not (uname and pre), "Pass `uname` or `pre`, not both"
    if not uname: return pre
    warn("`uname` is deprecated; pass e.g `pre=['/usr/bin/sudo','-u',uname]` instead", DeprecationWarning, stacklevel=4)
    return ['/usr/bin/sudo', '-u', uname]


def _gitres(args, out, err, returncode, ok_exit):
    if ok_exit is None: ok_exit = 1 if args and args[0] in _ok1 else 0
    if returncode not in (0, *listify(ok_exit)): raise CalledProcessError(returncode, ['git', *args], out, err)
    return GitRes(out, err, returncode)


def _runlocal(path, args, pre):
    r = subprocess.run(_gitcmd(path, args, pre), capture_output=True, text=True)
    return r.stdout, r.stderr, r.returncode


async def _arunlocal(path, args, pre):
    p = await asyncio.create_subprocess_exec(*_gitcmd(path, args, pre), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    out, err = await p.communicate()
    return out.decode(), err.decode(), p.returncode


def _argv(cmd, args, kwargs):
    paths = listify(kwargs.pop('__', None) or [])
    def short(k): return len(k)==1 or (len(k)<=3 and k.isalnum() and bool(opts:=_longopts(cmd)) and '--'+k not in opts)
    shorts,longs = partition((k for k,v in kwargs.items() if v is not False), short)
    opts = concat(('-'+k, str(kwargs[k])) for k in shorts if kwargs[k] is not True)
    opts += ['-'+k for k in shorts if kwargs[k] is True]
    longs = [('--'+k.replace('_', '-'), kwargs[k]) for k in longs]
    opts += [f'{k}={v}' for k,v in longs if v is not True] + [k for k,v in longs if v is True]
    if paths: opts += ['--', *map(str, paths)]
    return [cmd, *args, *opts]

@cache
def _longopts(cmd):
    try: r = subprocess.run(['git', cmd, '--git-completion-helper'], capture_output=True, text=True)
    except OSError: return set()
    return {o.rstrip('=') for o in r.stdout.split()} if r.returncode == 0 else set()
