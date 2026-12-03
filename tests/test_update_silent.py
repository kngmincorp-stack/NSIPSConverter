# -*- coding: utf-8 -*-
"""v1.2.1: 自動更新でウィンドウ・ダイアログ・コンソールを出さない。
ネットワーク・実際の更新・実機の設定は使わない。python -m pytest tests/test_update_silent.py"""
import os
import sys
import threading

import pytest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

import nsips_converter as nc  # noqa: E402
import update_launch  # noqa: E402
import time  # noqa: E402


# --- 起動時の見え方 ----------------------------------------------------------
@pytest.mark.parametrize("autostart, relaunch, last, expected", [
    (False, False, "1.1.0", (True, True)),      # v1.1.0 の更新処理（引数なし）→ 隠す
    (False, False, "1.0.0", (True, True)),
    (False, False, "1.2.0", (False, True)),     # v1.2.0 からの更新後の引数なし起動 = 手動 → 表示
    (False, False, "1.1.9", (True, True)),
    (False, False, "1.10.0", (False, True)),    # 版の比較は数値で（文字列比較しない）
    (True, True, "1.2.0", (True, True)),        # v1.2.0 の更新（非表示だった）
    (False, True, "1.2.0", (False, True)),      # v1.2.0 の更新（画面を開いていた）→ 表示
    (False, False, "", (False, False)),         # 新規インストール → 表示
    (False, False, None, (False, False)),
    (True, False, "", (True, False)),           # スタートアップ起動
])
def test_start_hidden(monkeypatch, autostart, relaunch, last, expected):
    monkeypatch.setattr(nc, "APP_VERSION", "1.2.1")
    assert nc.start_hidden(autostart, relaunch, last) == expected


def test_start_hidden_same_version_manual_is_shown(monkeypatch):
    monkeypatch.setattr(nc, "APP_VERSION", "1.2.1")
    assert nc.start_hidden(False, False, "1.2.1") == (False, False)


# --- 自動更新の流れ（Tk を使わない偽の App）-------------------------------
class FakeApp:
    def __init__(self, hidden=True):
        self.hidden = hidden
        self.logs = []
        self.scheduled = []
        self._scan_lock = threading.Lock()
        self._holding_scan_lock = False
        self._quitting = False
        self.quit_calls = 0
        self.shown = 0

    def after(self, ms, fn):
        self.scheduled.append((ms, fn))

    def log(self, m):
        self.logs.append(m)

    def is_hidden(self):
        return self.hidden

    def show_window(self):
        self.shown += 1

    is_idle = nc.App.is_idle
    try_hold_idle = nc.App.try_hold_idle
    release_idle = nc.App.release_idle

    def quit_app(self):
        self.quit_calls += 1
        self._quitting = True


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(nc, "ATTEMPT_PATH", str(tmp_path / "update_attempt.json"))
    monkeypatch.setattr(nc, "UPDATE_TMP_PREFIX", "zz_test_never_matches_")
    return tmp_path


def _new_exe(tmp_path, data=b"MZ" + b"\0" * 64):
    d = tmp_path / "prep"
    d.mkdir(exist_ok=True)
    p = d / "NSIPSConverter.exe"
    p.write_bytes(data)
    return str(p), str(d), len(data)


def _prepared_updater(app, tmp_path, auto=True, age=0):
    u = nc.Updater(app)
    u._auto = auto
    u._latest = "1.2.2"
    exe, d, size = _new_exe(tmp_path)
    u._prepared = (exe, d, size, time.time() - age)
    swaps = []
    u._swap = lambda new_exe, tmp_dir: swaps.append((new_exe, tmp_dir))
    return u, swaps


def test_auto_update_applies_when_hidden_and_idle_and_holds_lock(tmp_path):
    app = FakeApp(hidden=True)
    u, swaps = _prepared_updater(app, tmp_path)
    u._finish()
    assert len(swaps) == 1
    assert app._scan_lock.locked()           # 判定と同時に取り、終了まで持つ
    assert update_launch.load_attempt(nc.ATTEMPT_PATH)["target"] == "1.2.2"


def test_auto_update_waits_while_window_visible(tmp_path):
    app = FakeApp(hidden=False)
    u, swaps = _prepared_updater(app, tmp_path)
    u._finish()
    assert swaps == [] and app.scheduled[0][0] == nc.AUTO_UPDATE_RETRY_MS
    assert not app._scan_lock.locked()
    app.hidden = True                       # 画面を閉じた
    app.scheduled.pop(0)[1]()
    assert swaps


def test_auto_download_waits_until_hidden(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    started = []
    monkeypatch.setattr(nc.threading, "Thread",
                        lambda target, daemon=None, args=(): type("T", (), {"start": lambda s: started.append(target)})())
    app = FakeApp(hidden=False)
    u = nc.Updater(app)
    u._url = "https://example.invalid/x.exe"
    u._start_auto()
    assert started == []                     # 画面表示中はダウンロードしない
    app.hidden = True
    app.scheduled.pop(0)[1]()
    assert len(started) == 1
    u._auto_tick()
    assert len(started) == 1


def test_auto_update_waits_while_scanning(tmp_path):
    app = FakeApp(hidden=True)
    u, swaps = _prepared_updater(app, tmp_path)
    app._scan_lock.acquire()
    u._finish()
    assert swaps == []
    app._scan_lock.release()
    app.scheduled.pop(0)[1]()
    assert swaps


def test_stale_or_changed_prepared_is_discarded(tmp_path):
    app = FakeApp(hidden=True)
    u, swaps = _prepared_updater(app, tmp_path, age=update_launch.PREPARED_MAX_AGE_SEC + 5)
    u._finish()
    assert swaps == [] and u._prepared is None
    u2, swaps2 = _prepared_updater(app, tmp_path / "b" if (tmp_path / "b").mkdir() is None else tmp_path)
    open(u2._prepared[0], "ab").write(b"tampered")      # 大きさが変わった
    n = len(app.scheduled)
    u2._finish()
    assert swaps2 == [] and u2._prepared is None
    # 準備直後に確認へ落ちた: この起動中は取り直さない（30 秒ごとの再ダウンロードを防ぐ）
    assert u2._auto is False and len(app.scheduled) == n
    assert any("中止しました" in m for m in app.logs)


def test_changed_prepared_manual_does_not_redownload(tmp_path, monkeypatch):
    started = []
    monkeypatch.setattr(nc.threading, "Thread",
                        lambda target, daemon=None, args=(): type("T", (), {"start": lambda s: started.append(target)})())
    app = FakeApp(hidden=False)
    u, swaps = _prepared_updater(app, tmp_path, auto=False)
    open(u._prepared[0], "ab").write(b"x")
    u._finish()
    assert swaps == [] and started == [] and u._busy is False


def test_start_auto_not_writable_does_not_download(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(nc, "ATTEMPT_PATH", str(tmp_path / "no_dir" / "a.json"))
    started = []
    monkeypatch.setattr(nc.threading, "Thread",
                        lambda target, daemon=None, args=(): type("T", (), {"start": lambda s: started.append(target)})())
    app = FakeApp(hidden=True)
    u = nc.Updater(app)
    u._url = "https://example.invalid/x.exe"
    u._start_auto()
    assert started == [] and u._auto is False
    assert any("保存できない" in m for m in app.logs)


def test_unexpected_exception_in_swap_releases_lock(tmp_path):
    app = FakeApp(hidden=True)
    u, _ = _prepared_updater(app, tmp_path)

    def boom(*a):
        raise RuntimeError("unexpected")
    u._swap = boom
    u._finish()
    assert not app._scan_lock.locked() and u._prepared is None and app.quit_calls == 0
    assert any("開始できませんでした" in m for m in app.logs)


def test_swap_non_oserror_cleans_and_releases(monkeypatch, tmp_path):
    d = tmp_path / "upd2"
    d.mkdir()

    def boom(*a, **k):
        raise ValueError("bad env")
    monkeypatch.setattr(nc.subprocess, "Popen", boom)
    app = FakeApp(hidden=True)
    app.try_hold_idle()
    nc.Updater(app)._swap(str(d / "new.exe"), str(d))
    assert not d.exists() and not app._scan_lock.locked() and app.quit_calls == 0


def test_auto_update_stops_when_quitting(tmp_path):
    app = FakeApp(hidden=True)
    app._quitting = True
    u, swaps = _prepared_updater(app, tmp_path)
    u._finish()
    assert swaps == [] and app.scheduled == []


def test_attempt_not_recordable_releases_lock(tmp_path, monkeypatch):
    monkeypatch.setattr(nc, "ATTEMPT_PATH", str(tmp_path / "no_dir" / "a.json"))
    app = FakeApp(hidden=True)
    u, swaps = _prepared_updater(app, tmp_path)
    u._finish()
    assert swaps == [] and not app._scan_lock.locked()


def test_wait_message_logged_once(tmp_path):
    app = FakeApp(hidden=False)
    u, _ = _prepared_updater(app, tmp_path)
    for _ in range(4):
        u._finish()
    assert len([m for m in app.logs if "画面を閉じる" in m]) == 1


def test_manual_update_applies_even_if_visible(tmp_path):
    app = FakeApp(hidden=False)
    u, swaps = _prepared_updater(app, tmp_path, auto=False)
    u._finish()
    assert swaps


def test_silent_check_never_asks_and_respects_block(monkeypatch):
    monkeypatch.setattr(nc.messagebox, "askyesno", lambda *a, **k: pytest.fail("dialog"))
    app = FakeApp()
    u = nc.Updater(app)
    calls = []
    u._start_auto = lambda: calls.append("auto")
    u._done("9.9.9", "https://example.invalid/NSIPSConverter.exe", True, 123, "sha256:ab")
    assert calls == ["auto"] and u._size == 123 and u._digest == "sha256:ab"
    u.blocked_target = "9.9.9"
    u._done("9.9.9", "https://example.invalid/NSIPSConverter.exe", True)
    assert calls == ["auto"] and any("自動更新を止めています" in m for m in app.logs)
    u._done("9.9.10", "https://example.invalid/NSIPSConverter.exe", True)
    assert calls == ["auto", "auto"]


def test_manual_check_asks_even_if_blocked():
    app = FakeApp()
    u = nc.Updater(app)
    u.blocked_target = "9.9.9"
    calls = []
    u._ask = lambda: calls.append("ask")
    u._done("9.9.9", "https://example.invalid/NSIPSConverter.exe", False)
    assert calls == ["ask"]


def test_loop_stopped_after_two_attempts_and_notified_once(monkeypatch):
    monkeypatch.setattr(nc, "APP_VERSION", "1.2.1")

    class A(FakeApp):
        _startup_update_housekeeping = nc.App._startup_update_housekeeping

        def __init__(self):
            super().__init__()
            self.updater = nc.Updater(self)

        @property
        def root(self):
            return self

    for _ in range(2):
        a = A()
        a._startup_update_housekeeping()
        assert a.updater.blocked_target is None
        update_launch.record_attempt(nc.ATTEMPT_PATH, "1.2.2")
    a = A()
    a._startup_update_housekeeping()
    assert a.updater.blocked_target == "1.2.2" and len(a.scheduled) == 1   # 1 度だけ画面
    a2 = A()
    a2._startup_update_housekeeping()
    assert a2.updater.blocked_target == "1.2.2" and a2.scheduled == []


def test_start_auto_dev_mode_does_nothing(monkeypatch):
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    app = FakeApp()
    u = nc.Updater(app)
    u._url = "https://example.invalid/x.exe"
    u._start_auto()
    assert u._busy is False and u._auto is False


class FakeResp:
    def __init__(self, data, length=True):
        self.data = data
        self.pos = 0
        self.headers = {"Content-Length": str(len(data))} if length else {}

    def read(self, n):
        chunk = self.data[self.pos:self.pos + n]
        self.pos += n
        return chunk

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _run_download(monkeypatch, data, size=None, digest=None, min_size=10):
    import hashlib
    monkeypatch.setattr(nc, "MIN_EXE_BYTES", min_size)
    seen = {}

    def fake_urlopen(url, timeout=None, context=None):
        seen["timeout"] = timeout
        return FakeResp(data)
    monkeypatch.setattr(nc.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(nc, "UPDATE_TMP_PREFIX", "nsips_test_dl_")
    app = FakeApp()
    u = nc.Updater(app)
    u._url = "https://example.invalid/x.exe"
    u._busy = True
    u._size = size
    u._digest = digest if digest != "auto" else "sha256:" + hashlib.sha256(data).hexdigest()
    readies = []
    u._ready = lambda new_exe, tmp_dir, sz: readies.append((new_exe, tmp_dir, sz))
    u._apply()
    for _ms, fn in app.scheduled:
        fn()
    return u, app, readies, seen


def test_download_verified_ok(monkeypatch):
    import shutil
    data = b"MZ" + b"x" * 100
    u, app, readies, seen = _run_download(monkeypatch, data, size=len(data), digest="auto")
    assert len(readies) == 1 and readies[0][2] == len(data) and seen["timeout"] == nc.DOWNLOAD_TIMEOUT
    shutil.rmtree(readies[0][1], ignore_errors=True)


@pytest.mark.parametrize("data, size, digest", [
    (b"<html>not found</html>" * 5, None, None),            # exe ではない
    (b"MZ" + b"x" * 100, 999, None),                         # 公開情報と大きさが違う
    (b"MZ" + b"x" * 100, None, "sha256:" + "0" * 64),        # ハッシュ不一致
    (b"MZ", None, None),                                     # 小さすぎる
])
def test_download_rejected_and_temp_removed(monkeypatch, data, size, digest):
    import tempfile
    u, app, readies, _ = _run_download(monkeypatch, data, size=size, digest=digest)
    assert readies == [] and u._busy is False
    assert any("更新エラー" in m for m in app.logs)
    left = [n for n in os.listdir(tempfile.gettempdir()) if n.startswith("nsips_test_dl_")]
    assert left == []


def test_download_failure_logs_only(monkeypatch):
    app = FakeApp()
    u = nc.Updater(app)
    u._url = "https://example.invalid/x.exe"
    u._busy = True

    def boom(*a, **k):
        raise OSError("network down")
    monkeypatch.setattr(nc.urllib.request, "urlopen", boom)
    monkeypatch.setattr(nc.messagebox, "showerror", lambda *a, **k: pytest.fail("dialog"))
    u._apply()
    app.scheduled.pop(0)[1]()
    assert u._busy is False
    assert any("更新エラー" in m for m in app.logs)


def _swap_bat(monkeypatch, tmp_path, hidden=True):
    popen = []

    def fake_popen(args, **kw):
        popen.append((args, kw))
    monkeypatch.setattr(nc.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(nc.sys, "executable", str(tmp_path / "NSIPSConverter.exe"))
    monkeypatch.setenv("_PYI_APPLICATION_HOME_DIR", "C:\\old_mei")
    app = FakeApp(hidden=hidden)
    u = nc.Updater(app)
    u._swap(str(tmp_path / "new.exe"), str(tmp_path))
    args, kw = popen[0]
    return app, kw, open(args[-1], encoding="utf-8").read().splitlines()


def test_swap_bat_env_cleared_hidden_console_full_paths(monkeypatch, tmp_path):
    app, kw, bat = _swap_bat(monkeypatch, tmp_path)
    assert kw["creationflags"] == nc.subprocess.CREATE_NO_WINDOW
    assert "_PYI_APPLICATION_HOME_DIR" not in kw["env"]
    first_start = min(i for i, l in enumerate(bat) if l.startswith("start "))
    for k in ("_PYI_APPLICATION_HOME_DIR", "_PYI_ARCHIVE_FILE", "_PYI_PARENT_PROCESS_LEVEL"):
        assert bat.index('set "%s="' % k) < first_start
    for l in bat:
        low = l.lower()
        for cmd in ("timeout", "taskkill", "tasklist"):
            assert not low.startswith(cmd), l
    assert app.quit_calls == 1


def test_swap_bat_backup_restore_and_start_before_rmdir(monkeypatch, tmp_path):
    _app, _kw, bat = _swap_bat(monkeypatch, tmp_path)
    starts = [i for i, l in enumerate(bat) if l.startswith("start ")]
    assert len(starts) == 3                       # failed / nobackup / copied
    assert all("--autostart" in bat[i] and "--relaunch=" in bat[i] for i in starts)
    failed, nobackup, copied = bat.index(":failed"), bat.index(":nobackup"), bat.index(":copied")
    backup = [i for i, l in enumerate(bat) if l.startswith("copy /y") and l.endswith('.update_bak" > nul')]
    assert backup and backup[0] < bat.index(":retry")
    restore = [i for i, l in enumerate(bat) if ".update_bak\" \"" in l and l.startswith("copy /y")]
    assert restore and failed < restore[0] < starts[0] < nobackup    # 失敗時は戻してから起動
    rmdirs = [i for i, l in enumerate(bat) if l.startswith("rmdir ")]
    # 回帰: bat は一時フォルダの中にある。rmdir を start より先にすると新版が起動しない
    assert all(any(s < r for s in starts) for r in rmdirs)
    assert starts[-1] > copied and rmdirs[-1] > starts[-1]


def test_swap_oserror_cleans_temp_and_releases(monkeypatch, tmp_path):
    d = tmp_path / "upd"
    d.mkdir()
    (d / "new.exe").write_bytes(b"MZ")

    def boom(*a, **k):
        raise OSError("cannot start cmd")
    monkeypatch.setattr(nc.subprocess, "Popen", boom)
    app = FakeApp(hidden=True)
    app.try_hold_idle()
    u = nc.Updater(app)
    u._swap(str(d / "new.exe"), str(d))
    assert not d.exists() and not app._scan_lock.locked() and app.quit_calls == 0


def test_swap_bat_runs_start_after_copy_for_real(tmp_path):
    """実際の cmd で、bat が自分のいる一時フォルダを消す前に起動行まで進むこと（コンソールなし）。
    start の代わりに印を書く。exe の置き換え・taskkill は行わない。"""
    import subprocess
    tmp = tmp_path / "tmp"
    tmp.mkdir()
    marker = tmp_path / "started.txt"
    bat = tmp / "apply_update.bat"
    lines = ["@echo off", "chcp 65001 > nul", ":copied",
             'echo started > "%s"' % marker,              # ← start 行の位置
             'rmdir /s /q "%s" 2> nul' % tmp]
    bat.write_text("\r\n".join(lines) + "\r\n", encoding="utf-8")
    p = subprocess.Popen(["cmd", "/c", str(bat)], creationflags=subprocess.CREATE_NO_WINDOW)
    p.wait(timeout=30)
    assert marker.exists() and not tmp.exists()


def test_report_update_failure_logs_and_renames(tmp_path, monkeypatch):
    monkeypatch.setattr(nc, "BASE_DIR", str(tmp_path))
    (tmp_path / "update_error.log").write_text("[ERROR] copy failed")

    class A:
        logs = []

        def log(self, m):
            self.logs.append(m)
    a = A()
    nc.App._report_update_failure(a)
    assert any("適用できませんでした" in m for m in a.logs)
    assert not (tmp_path / "update_error.log").exists()
    nc.App._report_update_failure(a)        # 2 回目は出さない
    assert len(a.logs) == 1
