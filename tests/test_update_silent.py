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
        self._quitting = False
        self.quit_calls = 0

    def after(self, ms, fn):
        self.scheduled.append((ms, fn))

    def log(self, m):
        self.logs.append(m)

    def is_hidden(self):
        return self.hidden

    is_idle = nc.App.is_idle

    def quit_app(self):
        self.quit_calls += 1
        self._quitting = True


def _prepared_updater(app, auto=True):
    u = nc.Updater(app)
    u._busy = True
    u._auto = auto
    u._prepared = ("NEW.exe", "TMP")
    swaps = []
    u._swap = lambda new_exe, tmp_dir: swaps.append((new_exe, tmp_dir))
    return u, swaps


def test_auto_update_applies_when_hidden_and_idle():
    app = FakeApp(hidden=True)
    u, swaps = _prepared_updater(app)
    u._finish()
    assert swaps == [("NEW.exe", "TMP")]


def test_auto_update_waits_while_window_visible():
    app = FakeApp(hidden=False)
    u, swaps = _prepared_updater(app)
    u._finish()
    assert swaps == [] and app.scheduled[0][0] == nc.AUTO_UPDATE_RETRY_MS
    app.hidden = True                       # 画面を閉じた
    app.scheduled.pop(0)[1]()
    assert swaps


def test_auto_update_waits_while_scanning():
    app = FakeApp(hidden=True)
    u, swaps = _prepared_updater(app)
    app._scan_lock.acquire()
    u._finish()
    assert swaps == []
    app._scan_lock.release()
    app.scheduled.pop(0)[1]()
    assert swaps


def test_auto_update_stops_when_quitting():
    app = FakeApp(hidden=True)
    app._quitting = True
    u, swaps = _prepared_updater(app)
    u._finish()
    assert swaps == [] and app.scheduled == []


def test_wait_message_logged_once():
    app = FakeApp(hidden=False)
    u, _ = _prepared_updater(app)
    for _ in range(4):
        u._finish()
    assert len([m for m in app.logs if "更新の準備ができました" in m]) == 1


def test_manual_update_applies_even_if_visible():
    app = FakeApp(hidden=False)
    u, swaps = _prepared_updater(app, auto=False)
    u._finish()
    assert swaps


def test_silent_check_never_asks(monkeypatch):
    monkeypatch.setattr(nc.messagebox, "askyesno", lambda *a, **k: pytest.fail("dialog"))
    app = FakeApp()
    u = nc.Updater(app)
    calls = []
    u._start_auto = lambda: calls.append("auto")
    u._done("9.9.9", "https://example.invalid/NSIPSConverter.exe", silent=True)
    assert calls == ["auto"]


def test_manual_check_asks(monkeypatch):
    app = FakeApp()
    u = nc.Updater(app)
    calls = []
    u._ask = lambda: calls.append("ask")
    u._done("9.9.9", "https://example.invalid/NSIPSConverter.exe", silent=False)
    assert calls == ["ask"]


def test_start_auto_dev_mode_does_nothing(monkeypatch):
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    app = FakeApp()
    u = nc.Updater(app)
    u._url = "https://example.invalid/x.exe"
    u._start_auto()
    assert u._busy is False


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
    assert u._busy is False
    app.scheduled.pop(0)[1]()
    assert any("更新エラー" in m for m in app.logs)


def test_swap_bat_hidden_console_and_restarts_on_copy_failure(monkeypatch, tmp_path):
    popen = []

    def fake_popen(args, **kw):
        popen.append((args, kw))
    monkeypatch.setattr(nc.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(nc.sys, "executable", str(tmp_path / "NSIPSConverter.exe"))
    app = FakeApp(hidden=True)
    u = nc.Updater(app)
    u._swap(str(tmp_path / "new.exe"), str(tmp_path))
    args, kw = popen[0]
    assert kw["creationflags"] == nc.subprocess.CREATE_NO_WINDOW
    bat = open(args[-1], encoding="utf-8").read().splitlines()
    starts = [i for i, l in enumerate(bat) if l.startswith("start ")]
    failed = bat.index(":failed")
    copied = bat.index(":copied")
    # 置き換え失敗でも成功でも、同じ引数（非表示）で起動し直す
    assert len(starts) == 2 and failed < starts[0] < copied < starts[1]
    assert all("--autostart" in bat[i] and "--relaunch=" in bat[i] for i in starts)
    # 回帰: bat は一時フォルダの中にある。rmdir を先にすると次の行（start）が実行されず、
    # 更新後に新版が起動しなかった（v1.2.0 まで）。rmdir は各経路で start より後
    rmdirs = [i for i, l in enumerate(bat) if l.startswith("rmdir ")]
    assert len(rmdirs) == 2
    assert starts[0] < rmdirs[0] < copied and starts[1] < rmdirs[1]
    assert app.quit_calls == 1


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
