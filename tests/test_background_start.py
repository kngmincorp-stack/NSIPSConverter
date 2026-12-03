# -*- coding: utf-8 -*-
"""v1.2.0 スタートアップ時のバックグラウンド起動まわりのテスト。python -m pytest tests

・Run キー登録の移行判定（引数なしの自分の登録だけ --autostart を足す）
・非表示起動 / ×で隠す / ［終了］/ 起動失敗時にウィンドウを出す / 更新履歴の保留
"""
import os
import sys
import tkinter as tk

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import nsips_converter as nc  # noqa: E402

OWN = r"D:\Apps\NSIPS転記ツール\NSIPSConverter.exe"


# ---------------------------------------------------------------------------
# 書き換えるべきもの（過小マッチの防止）
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("cmd, expected_exe", [
    ('"%s"' % OWN, OWN),                                         # v1.1.0 が書いた形そのもの
    ('"%s"' % OWN.upper(), OWN.upper()),                         # 大文字小文字違い
    ('"%s"   ' % OWN, OWN),                                      # 末尾の空白
    ('  "%s"' % OWN, OWN),                                       # 先頭の空白
    ('"D:/Apps/NSIPS転記ツール/NSIPSConverter.exe"',
     "D:/Apps/NSIPS転記ツール/NSIPSConverter.exe"),               # スラッシュ区切り
    ('"D:\\Apps\\.\\NSIPS転記ツール\\NSIPSConverter.exe"',
     "D:\\Apps\\.\\NSIPS転記ツール\\NSIPSConverter.exe"),         # 冗長な .\
    (OWN, OWN),                                                  # 引用符なし
])
def test_migrates_own_registration_without_args(cmd, expected_exe):
    new = nc.migrated_run_command(cmd, OWN)
    assert new == '"%s" --autostart' % expected_exe


def test_unquoted_path_with_spaces_is_migrated():
    own = r"D:\事業 関連\NSIPSConverter.exe"
    assert nc.migrated_run_command(own, own) == '"%s" --autostart' % own


# ---------------------------------------------------------------------------
# 書き換えてはいけないもの（過剰マッチの防止）
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("cmd", [
    '"%s" --autostart' % OWN,                                    # 既に移行済み
    '"%s" --foo' % OWN,                                          # 利用者が手で付けた引数
    r'"C:\Other\NSIPSConverter.exe"',                            # 別フォルダのコピー
    r'"E:\Apps\NSIPS転記ツール\NSIPSConverter.exe"',             # 別ドライブ
    r'"D:\Apps\NSIPSConverter.exe"',                             # 親フォルダの同名 exe
    r'"D:\Apps\NSIPS転記ツール\NSIPSConverter.exe.bak"',         # 似た名前
    r'"D:\Apps\NSIPS転記ツール\NSIPSConverter2.exe"',            # 似た名前
    r'"D:\Apps\NSIPS転記ツール\NSIPSConverter.exe"x',            # 引用符直後に文字（曖昧）
    '"D:\\Apps\\NSIPS転記ツール\\NSIPSConverter.exe',            # 引用符が閉じていない
    '""',                                                        # 空の引用符
    '',
    '   ',
    None,
    r'%LOCALAPPDATA%\NSIPSConverter.exe',                        # 環境変数（展開して比較しない）
    r'cmd /c start "" "D:\Apps\NSIPS転記ツール\NSIPSConverter.exe"',  # 別プログラム経由
])
def test_does_not_touch_other_registrations(cmd):
    assert nc.migrated_run_command(cmd, OWN) is None


def test_no_own_exe_means_no_change():
    assert nc.migrated_run_command('"%s"' % OWN, "") is None
    assert nc.migrated_run_command('"%s"' % OWN, None) is None


def test_startup_command_has_autostart():
    assert nc.startup_command(OWN) == '"%s" --autostart' % OWN
    # 新しい登録は移行対象にならない（毎回書き換えない）
    assert nc.migrated_run_command(nc.startup_command(OWN), OWN) is None


def test_migrate_registry_noop_when_not_frozen(monkeypatch):
    # スクリプト実行（開発機）では実レジストリに触らない
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    assert nc.migrate_startup_registration() is None


# ---------------------------------------------------------------------------
# GUI（Tk を実際に作る。ネットワーク・レジストリ・更新確認は止める）
# ---------------------------------------------------------------------------
@pytest.fixture
def app_factory(tmp_path, monkeypatch):
    monkeypatch.setattr(nc, "CONFIG_PATH", str(tmp_path / "config.json"))
    monkeypatch.setattr(nc, "ATTEMPT_PATH", str(tmp_path / "update_attempt.json"))
    monkeypatch.setattr(nc, "UPDATE_TMP_PREFIX", "zz_test_never_matches_")
    monkeypatch.setattr(nc.Updater, "check_async", lambda self, silent=True: None)
    monkeypatch.setattr(nc, "migrate_startup_registration", lambda: None)
    monkeypatch.setattr(nc, "startup_enabled", lambda: False)
    roots = []

    def make(autostart=False, cfg=None):
        if cfg is not None:
            nc.save_config(cfg)
        root = tk.Tk()
        if autostart:
            root.withdraw()
        roots.append(root)
        return nc.App(root, autostart=autostart)

    yield make
    for r in roots:
        try:
            r.destroy()
        except tk.TclError:
            pass


def _pump(root, ms):
    import time
    end = time.monotonic() + ms / 1000.0
    while time.monotonic() < end:
        root.update()
        time.sleep(0.02)


def test_autostart_stays_hidden_and_starts_monitoring(app_factory, tmp_path):
    w, o = tmp_path / "w", tmp_path / "o"
    w.mkdir()
    o.mkdir()
    app = app_factory(autostart=True, cfg={"watch_folder": str(w), "output_folder": str(o)})
    _pump(app.root, 900)
    assert app.monitoring is True
    assert app.is_hidden()
    assert not app.root.winfo_ismapped()
    app.quit_app()


def test_manual_start_is_visible(app_factory, tmp_path):
    app = app_factory(autostart=False)
    _pump(app.root, 300)
    assert not app.is_hidden()
    app.quit_app()


def test_close_button_hides_and_keeps_monitoring(app_factory, tmp_path):
    w, o = tmp_path / "w", tmp_path / "o"
    w.mkdir()
    o.mkdir()
    app = app_factory(autostart=False, cfg={"watch_folder": str(w), "output_folder": str(o)})
    _pump(app.root, 900)
    assert app.monitoring
    app.on_close()
    _pump(app.root, 100)
    assert app.is_hidden()
    assert app.monitoring is True            # ×では止まらない
    assert app.root.winfo_exists()
    # 再表示できる
    app.show_window()
    _pump(app.root, 100)
    assert not app.is_hidden()
    app.quit_app()


def test_quit_button_stops(app_factory, tmp_path):
    w, o = tmp_path / "w", tmp_path / "o"
    w.mkdir()
    o.mkdir()
    app = app_factory(autostart=False, cfg={"watch_folder": str(w), "output_folder": str(o)})
    _pump(app.root, 900)
    app.quit_app()
    assert app.monitoring is False
    assert app._stop_evt.is_set()


def test_autostart_shows_window_when_monitoring_cannot_start(app_factory, tmp_path, monkeypatch):
    """非表示のまま止まっていることに誰も気づかない、を防ぐ。"""
    monkeypatch.setattr(nc, "AUTOSTART_RETRY_SEC", 0.05)       # 待ち時間を詰める
    monkeypatch.setattr(nc, "AUTOSTART_SHOW_AFTER", 3)
    app = app_factory(autostart=True, cfg={"watch_folder": str(tmp_path / "nope"),
                                           "output_folder": str(tmp_path / "nope2")})
    _pump(app.root, 450)                     # 初回試行（起動 0.5 秒後）の前
    assert app.is_hidden()
    _pump(app.root, 700)
    assert app.monitoring is False
    assert app._autostart_tries >= 3
    assert not app.is_hidden()               # 開始できないのでウィンドウを出した
    app.quit_app()


def test_update_check_failure_does_not_raise_name_error(monkeypatch):
    """回帰: 更新確認の失敗時、except を抜けた後のコールバックで e を参照して
    NameError になっていた。"""
    calls = []

    class FakeApp:
        def after(self, ms, fn):
            calls.append(fn)

        def log(self, m):
            calls.append(("log", m))

    def boom(*a, **k):
        raise OSError("network down")

    monkeypatch.setattr(nc.urllib.request, "urlopen", boom)
    u = nc.Updater(FakeApp())
    u._check(silent=False)
    fn = calls[0]
    fn()                                     # 修正前は NameError
    assert ("log", "更新チェック失敗: network down") in calls


def test_autostart_unconfigured_folders_shown_immediately(app_factory, monkeypatch):
    """フォルダ未設定（空）は待っても直らないので、すぐ表示する（再試行しない）。"""
    monkeypatch.setattr(nc, "AUTOSTART_RETRY_SEC", 0.05)
    app = app_factory(autostart=True, cfg={"watch_folder": "", "output_folder": ""})
    _pump(app.root, 900)
    assert not app.is_hidden()
    assert app._autostart_tries == 0
    app.quit_app()


def test_save_config_is_atomic_on_failure(tmp_path, monkeypatch):
    """書き込み途中で失敗しても元の config.json（フォルダ設定・処理済み記録）が残る。"""
    p = tmp_path / "config.json"
    monkeypatch.setattr(nc, "CONFIG_PATH", str(p))
    nc.save_config({"watch_folder": "W", "processed": ["a.txt"]})

    class Boom:
        pass

    nc.save_config({"watch_folder": "X", "bad": Boom()})     # json.dump が途中で失敗
    import json
    with open(p, encoding="utf-8") as f:
        assert json.load(f) == {"watch_folder": "W", "processed": ["a.txt"]}
    assert not (tmp_path / "config.json.tmp").exists()


def test_persist_concurrent_with_monitor_thread(app_factory, tmp_path):
    """×で隠す時の保存と監視スレッドの保存が同時に走っても壊れない。"""
    import json
    import threading as th
    app = app_factory(autostart=False, cfg={"watch_folder": str(tmp_path), "output_folder": str(tmp_path)})
    errors = []
    stop = th.Event()

    def monitor_like():
        i = 0
        try:
            while not stop.is_set():
                with app._persist_lock:
                    app.processed.add("f%06d.txt" % i)
                i += 1
                if i % 50 == 0:
                    app.persist()
        except Exception as e:
            errors.append(e)

    t = th.Thread(target=monitor_like)
    t.start()
    try:
        for _ in range(200):
            app.persist()          # 画面側の保存
    except Exception as e:
        errors.append(e)
    finally:
        stop.set()
        t.join()
    assert errors == []
    with open(nc.CONFIG_PATH, encoding="utf-8") as f:
        data = json.load(f)
    assert len(data["processed"]) > 0
    app.quit_app()


def test_quit_app_reaches_destroy_even_if_steps_fail(app_factory, monkeypatch):
    app = app_factory(autostart=False)
    _pump(app.root, 100)
    app.monitoring = True
    monkeypatch.setattr(app, "stop_monitor", lambda: (_ for _ in ()).throw(RuntimeError("x")))
    monkeypatch.setattr(app, "persist", lambda: (_ for _ in ()).throw(OSError("y")))
    app.quit_app()
    import tkinter
    with pytest.raises(tkinter.TclError):
        app.root.winfo_exists()      # 破棄済み


def test_autostart_retries_until_folder_appears(app_factory, tmp_path, monkeypatch):
    """PC 起動直後のネットワークドライブ待ち: 後から見えたら監視を始める。"""
    monkeypatch.setattr(nc, "AUTOSTART_RETRY_SEC", 0.05)
    monkeypatch.setattr(nc, "AUTOSTART_SHOW_AFTER", 10 ** 6)
    w, o = tmp_path / "w", tmp_path / "o"
    app = app_factory(autostart=True, cfg={"watch_folder": str(w), "output_folder": str(o)})
    _pump(app.root, 800)
    assert app.monitoring is False
    assert app._autostart_tries >= 1
    w.mkdir()
    o.mkdir()
    _pump(app.root, 500)
    assert app.monitoring is True
    assert app.is_hidden()
    app.quit_app()


def test_manual_start_does_not_retry(app_factory, tmp_path, monkeypatch):
    monkeypatch.setattr(nc, "AUTOSTART_RETRY_SEC", 0.05)
    app = app_factory(autostart=False, cfg={"watch_folder": str(tmp_path / "x"),
                                            "output_folder": str(tmp_path / "y")})
    _pump(app.root, 900)
    assert app._autostart_tries == 0
    app.quit_app()


def test_changelog_deferred_until_shown(app_factory, tmp_path, monkeypatch):
    opened = []
    monkeypatch.setattr(nc.App, "_changelog_window",
                        lambda self, text, title: opened.append(title))
    app = app_factory(autostart=True, cfg={"last_seen_version": "0.0.1"})
    _pump(app.root, 300)
    assert opened == []                      # 非表示起動中は出さない
    assert app._pending_changelog is not None
    app.show_window()                        # ランチャー等で表示された
    _pump(app.root, 600)
    assert len(opened) == 1
    app.show_window()
    _pump(app.root, 300)
    assert len(opened) == 1                  # 2 回は出さない
    app.quit_app()


def test_changelog_shown_immediately_when_visible(app_factory, monkeypatch):
    opened = []
    monkeypatch.setattr(nc.App, "_changelog_window",
                        lambda self, text, title: opened.append(title))
    app = app_factory(autostart=False, cfg={"last_seen_version": "0.0.1"})
    _pump(app.root, 200)
    assert len(opened) == 1
    app.quit_app()


def test_update_relaunch_keeps_hidden_state(app_factory, monkeypatch, tmp_path):
    """自動更新の再起動で、非表示なら --autostart、表示中なら付けない。"""
    written = {}

    def fake_popen(args, **kw):
        with open(args[-1], encoding="utf-8") as f:
            written["bat"] = f.read()

        class P:
            pass
        return P()

    monkeypatch.setattr(nc.subprocess, "Popen", fake_popen)
    for hidden in (True, False):
        app = app_factory(autostart=hidden)
        _pump(app.root, 100)
        d = tmp_path / ("u%d" % hidden)
        d.mkdir()
        app.updater._swap(str(d / "NSIPSConverter.exe"), str(d))
        start_line = [l for l in written["bat"].splitlines() if l.startswith("start ")][0]
        assert "--relaunch" in start_line
        assert ("--autostart" in start_line) is hidden
        assert app._quitting
