# -*- coding: utf-8 -*-
"""更新直後の起動の判定（update_launch.py）。NSIPS / Cloud Printer / Gmail PNG Converter で同一内容。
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
