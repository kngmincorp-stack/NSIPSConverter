# -*- coding: utf-8 -*-
"""instance_guard の単体テスト（Windows 専用）。python -m pytest tests"""
import os
import sys
import time
import uuid
import subprocess

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import instance_guard  # noqa: E402

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")


def _name():
    # テストごとに一意の名前（実アプリのミューテックスと絶対に重ならない）
    return f"Local\\IGTest_{uuid.uuid4().hex}"


def _holder(name, hold_sec):
    """別プロセスでミューテックスを hold_sec 秒保持する。保持開始まで待って返す。"""
    code = (
        "import ctypes,sys,time\n"
        "k=ctypes.WinDLL('kernel32',use_last_error=True)\n"
        "k.CreateMutexW.restype=ctypes.c_void_p\n"
        f"h=k.CreateMutexW(None,False,{name!r})\n"
        "print('held',flush=True)\n"
        f"time.sleep({hold_sec})\n"
    )
    p = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
    assert p.stdout.readline().strip() == "held"
    return p


def test_first_acquire_succeeds():
    assert instance_guard.acquire(_name()) is True


def test_second_acquire_in_same_process_is_refused():
    n = _name()
    assert instance_guard.acquire(n) is True
    assert instance_guard.acquire(n) is False


def test_refused_while_other_process_holds():
    n = _name()
    p = _holder(n, 5)
    try:
        t0 = time.monotonic()
        assert instance_guard.acquire(n) is False
        assert time.monotonic() - t0 < 1.0      # wait_sec=0 は即答
    finally:
        p.kill()
        p.wait()


def test_wait_succeeds_after_other_process_exits():
    """自動更新後の再起動: 旧版の終了が遅れても待ってから起動できる。"""
    n = _name()
    p = _holder(n, 2)
    try:
        t0 = time.monotonic()
        assert instance_guard.acquire(n, wait_sec=10) is True
        assert 1.0 < time.monotonic() - t0 < 9.0
    finally:
        p.kill()
        p.wait()


def test_wait_gives_up_after_timeout():
    n = _name()
    p = _holder(n, 10)
    try:
        t0 = time.monotonic()
        assert instance_guard.acquire(n, wait_sec=1.5) is False
        assert time.monotonic() - t0 < 4.0
    finally:
        p.kill()
        p.wait()


def test_killed_holder_releases_guard():
    """強制終了（タスクマネージャー等）でもガードが残らない。"""
    n = _name()
    p = _holder(n, 30)
    p.kill()
    p.wait()
    assert instance_guard.acquire(n) is True


def test_wait_does_not_steal_from_live_holder():
    """待機中でも、先行プロセスが生きている間は取らない（二重起動にならない）。"""
    n = _name()
    p = _holder(n, 4)
    try:
        assert instance_guard.acquire(n, wait_sec=1.0) is False
        assert p.poll() is None
    finally:
        p.kill()
        p.wait()


def test_show_existing_is_noop_when_not_frozen():
    # スクリプト実行では python.exe が対象になるため、何もしない
    assert instance_guard.show_existing() is False


def _copy_ping(tmp_path, sub):
    d = tmp_path / sub
    d.mkdir()
    exe = d / "IGTestSleeper.exe"
    import shutil
    shutil.copy2(os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "System32", "PING.EXE"), exe)
    return str(exe)


def _start(exe):
    return subprocess.Popen([exe, "-n", "60", "127.0.0.1"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=subprocess.CREATE_NO_WINDOW)


def _target_of(pid):
    """実プロセスの (pid, 作成時刻)。bat が --relaunch=PID:作成時刻 で渡すものと同じ。"""
    h = instance_guard._k32.OpenProcess(instance_guard.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    assert h
    try:
        return pid, instance_guard._creation_time(h)
    finally:
        instance_guard._k32.CloseHandle(h)


def _cleanup(*ps):
    for p in ps:
        if p.poll() is None:
            p.kill()
        p.wait()


def test_take_over_kills_only_the_specified_old_process(tmp_path):
    """指定した旧プロセスだけを止め、同じパスの別プロセス（ランチャーから起動された
    正常なインスタンス役）は止めない。"""
    a = _copy_ping(tmp_path, "a")
    old, healthy = _start(a), _start(a)
    try:
        time.sleep(0.5)
        assert instance_guard.take_over(_target_of(old.pid), a) == 1
        assert old.wait(5) is not None
        time.sleep(0.3)
        assert healthy.poll() is None
    finally:
        _cleanup(old, healthy)


def test_take_over_without_target_kills_nobody(tmp_path):
    a = _copy_ping(tmp_path, "a")
    p = _start(a)
    try:
        time.sleep(0.5)
        assert instance_guard.take_over(None, a) == 0
        time.sleep(0.3)
        assert p.poll() is None
    finally:
        _cleanup(p)


def test_take_over_path_mismatch_kills_nobody(tmp_path):
    """指定 PID が別の場所の同名 exe（＝別コピー）なら止めない。"""
    a = _copy_ping(tmp_path, "a")
    b = _copy_ping(tmp_path, "b")
    pb = _start(b)
    try:
        time.sleep(0.5)
        assert instance_guard.take_over(_target_of(pb.pid), a) == 0
        time.sleep(0.3)
        assert pb.poll() is None
    finally:
        _cleanup(pb)


def test_take_over_creation_time_mismatch_kills_nobody(tmp_path):
    """PID が別プロセスに再利用された場合（作成時刻が違う）は止めない。"""
    a = _copy_ping(tmp_path, "a")
    p = _start(a)
    try:
        time.sleep(0.5)
        pid, ct = _target_of(p.pid)
        assert instance_guard.take_over((pid, ct - 1), a) == 0
        assert instance_guard.take_over((pid, ct + 10_000_000), a) == 0
        time.sleep(0.3)
        assert p.poll() is None
    finally:
        _cleanup(p)


def test_take_over_never_kills_self():
    me = _target_of(os.getpid())
    assert instance_guard.take_over(me, sys.executable) == 0


def test_take_over_dead_pid_is_noop(tmp_path):
    a = _copy_ping(tmp_path, "a")
    p = _start(a)
    t = _target_of(p.pid)
    p.kill()
    p.wait()
    assert instance_guard.take_over(t, a) == 0


def test_take_over_noop_when_not_frozen_and_no_path():
    assert instance_guard.take_over((12345, 1)) == 0


@pytest.mark.parametrize("argv, expected", [
    (["--relaunch=1234:5678"], (True, (1234, 5678))),
    (["--autostart", "--relaunch=1234:5678"], (True, (1234, 5678))),
    (["--relaunch"], (True, None)),                 # 旧形式（PID なし）→ 誰も止めない
    (["--relaunch=abc:1"], (True, None)),
    (["--relaunch=1234"], (True, None)),
    (["--relaunch=0:5"], (True, None)),
    (["--relaunch=-1:5"], (True, None)),
    (["--relaunch=5:0"], (True, None)),
    (["--relaunched"], (False, None)),               # 似た名前は対象外
    (["--autostart"], (False, None)),
    ([], (False, None)),
])
def test_parse_relaunch(argv, expected):
    assert instance_guard.parse_relaunch(argv) == expected


def test_relaunch_arg_identifies_self():
    arg = instance_guard.relaunch_arg()
    rel, target = instance_guard.parse_relaunch([arg])
    assert rel and target == _target_of(os.getpid())


def test_relaunch_takes_over_only_with_target(monkeypatch):
    """--relaunch: 待っても取れない → 指定の旧プロセスを止めて引き継ぐ。"""
    n = _name()
    p = _holder(n, 30)
    seen = []
    try:
        def fake_take_over(target, exe_path=None):
            seen.append(target)
            p.kill()
            p.wait()
            return 1
        monkeypatch.setattr(instance_guard, "take_over", fake_take_over)
        msgs = []
        ok, killed = instance_guard.acquire_for_relaunch(
            n, 1.0, target=(p.pid, 1), _message=lambda *a: msgs.append(a))
        assert ok and killed == 1 and msgs == [] and seen == [(p.pid, 1)]
    finally:
        _cleanup(p)


def test_relaunch_without_target_notifies_and_kills_nobody(tmp_path):
    """PID 指定なし（旧版の bat 等）: 誰も止めず、待っても取れなければ通知して終わる。"""
    n = _name()
    p = _holder(n, 30)
    try:
        msgs = []
        ok, killed = instance_guard.acquire_for_relaunch(n, 1.0, target=None, title="T",
                                                         _message=lambda *a: msgs.append(a))
        assert ok is False and killed == 0
        assert len(msgs) == 1 and "起動し直して" in msgs[0][1]
        assert p.poll() is None
    finally:
        _cleanup(p)


def test_relaunch_with_unmatched_target_notifies(tmp_path):
    """指定 PID が一致しない（ランチャーから起動された正常なインスタンスが持っている）:
    止めずに通知。"""
    n = _name()
    p = _holder(n, 30)
    try:
        msgs = []
        ok, killed = instance_guard.acquire_for_relaunch(
            n, 1.0, target=(p.pid, 1), exe_path=_copy_ping(tmp_path, "x"),
            _message=lambda *a: msgs.append(a))
        assert ok is False and killed == 0 and len(msgs) == 1
        assert p.poll() is None
    finally:
        _cleanup(p)


def test_relaunch_released_while_waiting_takes_over_normally():
    """待っている間に旧版が終われば、誰も止めずに引き継ぐ。"""
    n = _name()
    p = _holder(n, 2)
    try:
        msgs = []
        ok, killed = instance_guard.acquire_for_relaunch(n, 10, target=None,
                                                         _message=lambda *a: msgs.append(a))
        assert ok and killed == 0 and msgs == []
    finally:
        _cleanup(p)


def test_relaunch_normal_case_no_message():
    n = _name()
    msgs = []
    ok, killed = instance_guard.acquire_for_relaunch(n, 1.0, _message=lambda *a: msgs.append(a))
    assert ok and killed == 0 and msgs == []


def test_show_existing_with_no_process():
    assert instance_guard.show_existing(r"C:\no\such\dir\NoSuchApp_xyz.exe") is False
