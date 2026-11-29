import asyncio, io
from contextlib import redirect_stdout
from pathlib import Path
from subprocess import CalledProcessError
import pytest
from fastgit import Git, callgit, get_top


def test_sync_lifecycle_and_options(tmp_path):
    assert get_top(tmp_path) is None
    g = Git(tmp_path)
    assert not g.exists
    msg = g.init(b='main')
    g.config('user.name', 'fastgit')
    g.config('user.email', 'fastgit@example.com')
    assert g.top() in msg and get_top(tmp_path) in msg
    assert g.commits == [] and g.current_branch == 'main'

    (g.d/'a.txt').write_text('a\n\n')
    g.add('a.txt')
    g.commit(m='first')
    assert g.log(n=1, format='%s') == 'first'
    assert g.log(n=1, format='%s', p=False) == 'first'
    assert g.last_commit == 'first'

    (g.d/'a.txt').write_text('b\n\n')
    assert g.status('-s') == ' M a.txt'
    diff_res = g.diff()
    assert diff_res.stdout.endswith(' \n')
    (g.d/'change.patch').write_text(diff_res.stdout)
    (g.d/'a.txt').write_text('a\n\n')
    g.apply('change.patch')
    assert (g.d/'a.txt').read_text() == 'b\n\n'
    g.commit(am='second')
    assert g.log(n=1, format='%s') == 'second'

    res = g.checkout('-b', 'tmp')
    assert not res.stdout and 'Switched' in res.stderr and 'Switched' in res
    assert g.current_branch == 'tmp'


def test_errors_ok_exit_and_runners(tmp_path):
    assert Git(tmp_path).log(mute_errors=True) is None
    buf = io.StringIO()
    with redirect_stdout(buf): Git(tmp_path).log()
    assert buf.getvalue().startswith('ERROR: git log: fatal:')
    with pytest.raises(CalledProcessError): Git(tmp_path, raise_exc=True).log()
    with pytest.raises(CalledProcessError): Git(tmp_path).log(raise_exc=True)

    g = Git(tmp_path, raise_exc=True)
    g.init(b='main')
    g.config('user.name', 'fastgit')
    g.config('user.email', 'fastgit@example.com')
    (g.d/'f.txt').write_text('base')
    g.add('f.txt')
    g.commit(m='base')
    g.checkout('-b', 'side')
    (g.d/'f.txt').write_text('side')
    g.commit('-a', m='side')
    g.checkout('main')
    (g.d/'f.txt').write_text('main')
    g.commit('-a', m='main')
    assert g.merge_base('--is-ancestor', 'main', 'side').returncode == 1
    assert g.merge_base('--is-ancestor', 'main~1', 'side').returncode == 0
    conflicted = g.merge_tree('--write-tree', 'main', 'side')
    assert conflicted.returncode == 1 and 'f.txt' in conflicted

    res = Git(tmp_path).commit(m='x', a=True, ok_exit=1)
    assert res.returncode == 1 and 'nothing' in res
    with pytest.raises(CalledProcessError): g.grep('x', ok_exit=0, raise_exc=True)

    calls = []
    def runner(path, args, pre=None):
        calls.append((path, args, pre))
        return 'HEAD is at abc1234', '', 0
    assert Git('~/nonexistent', runner=runner).show(s=True) == 'HEAD is at abc1234'
    assert calls[0][0] == Path('~/nonexistent')
    assert get_top('/nonexistent', runner=lambda p, a, pre=None: ('/repo\n', '', 0)) == '/repo'
    with pytest.raises(AssertionError, match='not both'): callgit(tmp_path, 'status', uname='x', pre=['env'])


def test_async_client(tmp_path):
    async def run():
        g = Git(tmp_path, sync=False)
        await g.init(b='main')
        await g.config('user.name', 'fastgit')
        await g.config('user.email', 'fastgit@example.com')
        (g.d/'a.txt').write_text('a')
        await g.add('a.txt')
        await g.commit(m='first')
        assert await g.log(n=1, format='%s') == 'first'
        assert len(await g.commits) == 1
        assert await g.current_branch == 'main'
        assert await g.exists
        assert (await g.grep('nope')).returncode == 1
        assert await g.log('--bad-flag', mute_errors=True) is None
        with pytest.raises(CalledProcessError): await g.rev_parse('nope', raise_exc=True)
    asyncio.run(run())
