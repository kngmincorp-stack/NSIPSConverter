# -*- coding: utf-8 -*-
"""自動更新の共通部品（update_launch.py）。NSIPS / Cloud Printer / Gmail PNG Converter /
FAX Print Receiver で同一内容。
実機の設定・記録には触れない（一時フォルダだけを使う）。python -m pytest tests/test_update_launch.py"""
import os
import sys

import pytest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

import update_launch as ul  # noqa: E402


# --- 隠すべき（更新直後の初回起動）---------------------------------------
@pytest.mark.parametrize("last, cur, has_settings", [
    ("1.0.12", "1.0.13", True),      # 記録あり・版が違う
    ("1.0.12", "1.0.13", False),     # 設定の有無に関係なく、記録が違えば更新直後
    ("1.0.9", "1.0.10", True),       # 桁が増える版
    ("1.0.14", "1.0.13", True),      # 版を戻した公開（ロールバック）も更新
    (None, "1.0.13", True),          # 記録を始める前の版から更新（設定あり）
    ("", "1.0.13", True),            # 空の記録は記録なし扱い
])
def test_hidden_after_update(last, cur, has_settings):
    assert ul.launched_after_update(last, cur, has_settings) is True


# --- 隠してはいけない -------------------------------------------------------
@pytest.mark.parametrize("last, cur, has_settings", [
    (None, "1.0.13", False),         # 新規インストール（設定なし）
    ("", "1.0.13", False),
    ("1.0.13", "1.0.13", True),      # 同じ版の通常起動
    (" 1.0.13\n", "1.0.13", True),   # 前後の空白・改行
    (ul.UNREADABLE, "1.0.13", True), # 記録を読めない
    ("1.0.12", "0.0.0", True),       # 自分の版が分からない（VERSION 欠落）
    ("1.0.12", "", True),
    (None, None, True),
])
def test_not_hidden(last, cur, has_settings):
    assert ul.launched_after_update(last, cur, has_settings) is False


def test_note_launch_sequence(tmp_path):
    """更新直後の 1 回だけ隠し、2 回目以降の手動起動は表示する。"""
    m = str(tmp_path / ul.MARKER_NAME)
    assert ul.note_launch(m, "1.0.13", has_settings=True) is True     # 旧版（記録なし）から更新
    assert ul.read_marker(m) == "1.0.13"
    assert ul.note_launch(m, "1.0.13", has_settings=True) is False    # 次の手動起動
    assert ul.note_launch(m, "1.0.14", has_settings=True) is True     # 次の更新
    assert ul.note_launch(m, "1.0.14", has_settings=True) is False


def test_note_launch_fresh_install(tmp_path):
    m = str(tmp_path / ul.MARKER_NAME)
    assert ul.note_launch(m, "1.0.13", has_settings=False) is False
    assert ul.read_marker(m) == "1.0.13"     # 次の更新を見分けられるよう記録は始める


def test_note_launch_cannot_record_does_not_hide(tmp_path):
    """記録できない場所では隠さない（毎回の手動起動を隠し続けないため）。"""
    m = str(tmp_path / "no_such_dir" / ul.MARKER_NAME)
    assert ul.note_launch(m, "1.0.13", has_settings=True) is False
    assert ul.read_marker(m) is None


def test_note_launch_unreadable_marker(tmp_path):
    m = tmp_path / ul.MARKER_NAME
    m.write_bytes(b"\xff\xfe\x00bad")       # 壊れた記録
    assert ul.read_marker(str(m)) is ul.UNREADABLE
    assert ul.note_launch(str(m), "1.0.13", has_settings=True) is False
    assert ul.read_marker(str(m)) == "1.0.13"   # 書き直して次回から判定できる


def test_marker_with_bom_is_same_version(tmp_path):
    m = tmp_path / ul.MARKER_NAME
    m.write_bytes("﻿1.0.13\r\n".encode("utf-8"))
    assert ul.note_launch(str(m), "1.0.13", has_settings=True) is False


def test_marker_is_directory_is_unreadable(tmp_path):
    m = tmp_path / ul.MARKER_NAME
    m.mkdir()
    assert ul.read_marker(str(m)) is ul.UNREADABLE
    assert ul.note_launch(str(m), "1.0.13", has_settings=True) is False


def test_write_marker_leaves_no_tmp(tmp_path):
    m = str(tmp_path / ul.MARKER_NAME)
    assert ul.write_marker(m, "1.2.3")
    assert os.listdir(str(tmp_path)) == [ul.MARKER_NAME]


# --- やり直しループの歯止め ----------------------------------------------------
def test_attempt_blocks_after_two_failures_and_notifies_once(tmp_path):
    a = str(tmp_path / ul.ATTEMPT_NAME)
    assert ul.check_attempt(a, "1.0.13") == (None, False)        # 記録なし
    assert ul.record_attempt(a, "1.0.14")                        # 1 回目の適用
    assert ul.check_attempt(a, "1.0.13") == (None, False)        # 失敗して旧版で起動: まだ試す
    assert ul.record_attempt(a, "1.0.14")                        # 2 回目
    assert ul.check_attempt(a, "1.0.13") == ("1.0.14", True)     # 止める・1 度だけ知らせる
    assert ul.check_attempt(a, "1.0.13") == ("1.0.14", False)    # 2 回目以降は知らせない
    assert ul.auto_allowed("1.0.14", "1.0.14") is False
    assert ul.auto_allowed("1.0.14", "v1.0.14") is False
    assert ul.auto_allowed("1.0.14", "1.0.15") is True           # より新しい版は試す
    assert ul.auto_allowed(None, "1.0.14") is True


def test_attempt_cleared_when_updated(tmp_path):
    a = str(tmp_path / ul.ATTEMPT_NAME)
    ul.record_attempt(a, "1.0.14")
    assert ul.check_attempt(a, "1.0.14") == (None, False)        # 更新できた
    assert not os.path.exists(a)
    ul.record_attempt(a, "1.0.14")
    ul.record_attempt(a, "1.0.14")
    assert ul.check_attempt(a, "1.0.15") == (None, False)        # 目標以上
    assert not os.path.exists(a)


def test_attempt_version_mismatch_loop_is_stopped(tmp_path):
    """タグは 1.0.14 なのに中身が 1.0.13（版ずれ）→ 2 回で止まる。"""
    a = str(tmp_path / ul.ATTEMPT_NAME)
    for _ in range(2):
        assert ul.check_attempt(a, "1.0.13")[0] is None
        ul.record_attempt(a, "1.0.14")
    assert ul.check_attempt(a, "1.0.13")[0] == "1.0.14"


def test_attempt_new_target_resets_count(tmp_path):
    a = str(tmp_path / ul.ATTEMPT_NAME)
    ul.record_attempt(a, "1.0.14")
    ul.record_attempt(a, "1.0.14")
    ul.record_attempt(a, "1.0.15")
    rec = ul.load_attempt(a)
    assert rec["target"] == "1.0.15" and rec["count"] == 1 and rec["notified"] is False
    assert "time" in rec


@pytest.mark.parametrize("content", [b"", b"{bad", b"[]", b'{"count": 5}', b'{"target": 1}'])
def test_attempt_broken_record_is_ignored(tmp_path, content):
    a = tmp_path / ul.ATTEMPT_NAME
    a.write_bytes(content)
    assert ul.check_attempt(str(a), "1.0.13") == (None, False)
    assert ul.record_attempt(str(a), "1.0.14")
    assert ul.load_attempt(str(a))["count"] == 1


def test_attempt_writable(tmp_path):
    assert ul.attempt_writable(str(tmp_path / ul.ATTEMPT_NAME)) is True
    assert os.listdir(str(tmp_path)) == []                       # 試し書きを残さない
    assert ul.attempt_writable(str(tmp_path / "no_dir" / ul.ATTEMPT_NAME)) is False


def test_version_tuple():
    assert ul.is_newer("1.0.10", "1.0.9")
    assert not ul.is_newer("1.0.9", "1.0.10")
    assert not ul.is_newer("v1.2.0", "1.2.0")
    assert ul.version_tuple("1.2") == (1, 2, 0)


# --- bat の共通部品・一時フォルダ ----------------------------------------------
def test_clean_env_removes_pyinstaller_vars():
    env = {"PATH": "x", "_PYI_APPLICATION_HOME_DIR": "a", "_PYI_ARCHIVE_FILE": "b",
           "_PYI_PARENT_PROCESS_LEVEL": "1", "_MEIPASS2": "c", "_pyi_lower": "d", "TEMP": "t"}
    assert ul.clean_env(env) == {"PATH": "x", "TEMP": "t"}
    lines = ul.bat_env_clear_lines()
    for k in ("_PYI_APPLICATION_HOME_DIR", "_PYI_ARCHIVE_FILE", "_PYI_PARENT_PROCESS_LEVEL"):
        assert 'set "%s="' % k in lines


def test_system_commands_are_full_paths():
    for c in (ul.TIMEOUT, ul.TASKLIST, ul.TASKKILL, ul.FIND, ul.PING, ul.ROBOCOPY, ul.XCOPY):
        assert c.startswith("%SystemRoot%\\System32\\")
        assert os.path.isfile(os.path.expandvars(c))


def test_cleanup_stale_dirs(tmp_path):
    old = tmp_path / "cloudprinter_update_old"
    new = tmp_path / "cloudprinter_update_new"
    other = tmp_path / "otherapp_update_old"
    f = tmp_path / "cloudprinter_update_file"
    for d in (old, new, other):
        d.mkdir()
        (d / "x.bin").write_bytes(b"x")
    f.write_bytes(b"x")
    t = os.path.getmtime(str(new))
    os.utime(str(old), (t - 3600, t - 3600))
    os.utime(str(other), (t - 3600, t - 3600))
    os.utime(str(f), (t - 3600, t - 3600))
    assert ul.cleanup_stale_dirs("cloudprinter_update_", base=str(tmp_path), now=t + 1) == 1
    assert not old.exists() and new.exists() and other.exists() and f.exists()
    assert ul.cleanup_stale_dirs("", base=str(tmp_path)) == 0


def _blob(tmp_path, data):
    import hashlib
    p = tmp_path / "u.bin"
    p.write_bytes(data)
    return str(p), hashlib.sha256(data).hexdigest()


def test_verify_download_ok(tmp_path):
    data = b"MZ" + b"x" * 100
    p, h = _blob(tmp_path, data)
    ul.verify_download(p, h, len(data), len(data), "sha256:" + h.upper(), require_exe=True)
    ul.verify_download(p, h, None, None, None, require_exe=True)     # 情報が無い場合は検査できる分だけ


@pytest.mark.parametrize("kw, msg", [
    (dict(content_length=999), "不完全"),
    (dict(api_size=999), "大きさ"),
    (dict(api_digest="sha256:" + "0" * 64), "ハッシュ"),
    (dict(min_size=10 ** 6), "小さすぎ"),
])
def test_verify_download_rejects(tmp_path, kw, msg):
    p, h = _blob(tmp_path, b"MZ" + b"x" * 100)
    with pytest.raises(ValueError, match=msg):
        ul.verify_download(p, h, **kw)


def test_verify_download_rejects_non_exe(tmp_path):
    p, h = _blob(tmp_path, b"<html>404</html>")
    with pytest.raises(ValueError, match="exe"):
        ul.verify_download(p, h, require_exe=True)


def test_prepared_is_fresh():
    assert ul.prepared_is_fresh(1000.0, now=1000.0 + ul.PREPARED_MAX_AGE_SEC - 1)
    assert not ul.prepared_is_fresh(1000.0, now=1000.0 + ul.PREPARED_MAX_AGE_SEC + 1)
