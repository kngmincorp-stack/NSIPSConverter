# -*- coding: utf-8 -*-
"""更新直後の起動を見分ける（ウィンドウを出さずに起動するため）。

旧版の自動更新は、更新後に引数なしで新版を起動する（旧版のコードは変えられない）。
新版の側で「前回起動した版」と今の版を比べ、違えば更新直後の初回起動とみなす。

・記録あり・版が違う → 更新直後（隠す）
・記録あり・版が同じ → 通常の起動（従来どおり表示）
・記録なし・設定あり → 記録を始める前の版から更新された直後（隠す）
・記録なし・設定なし → 新規インストール（表示）
・記録を読めない（ロック等）→ 判定しない（表示）
・今回の版を記録できない → 隠さない（記録できないまま毎回隠し続けるのを防ぐ）

この判定は「引数なしで起動された」ときだけ使う。--autostart は元から非表示、
--relaunch（12/03 版以降の更新）は旧版が付けた --autostart の有無に従う。

このファイルは NSIPS / Cloud Printer / Gmail PNG Converter で同一内容に保つ
（tests/test_update_launch.py も同一）。
"""
import os
import time

MARKER_NAME = "last_run_version.txt"

# 読めなかったことを表す値（「記録なし」とは区別する）
UNREADABLE = object()


def launched_after_update(last_version, current_version, has_settings):
    """更新直後の初回起動か。last_version: 前回起動した版（記録なしは None か ""）。"""
    if last_version is UNREADABLE:
        return False
    cur = (current_version or "").strip()
    if not cur or cur == "0.0.0":
        return False            # 自分の版が分からない（VERSION 欠落等）→ 判定しない
    last = (last_version or "").strip()
    if last:
        return last != cur
    return bool(has_settings)


def read_marker(path):
    """前回起動した版。ファイルが無ければ None、読めなければ UNREADABLE。"""
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            return f.read(64).strip()
    except UnicodeDecodeError:
        return UNREADABLE
    except FileNotFoundError:
        return None
    except OSError:
        return UNREADABLE


def write_marker(path, version):
    """今回の版を記録する（一時ファイル→置き換え。途中で落ちても壊れた記録を残さない）。"""
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(version)
            f.flush()
            os.fsync(f.fileno())
        for _ in range(20):
            try:
                os.replace(tmp, path)
                return True
            except PermissionError:
                time.sleep(0.05)    # ウイルス対策等が一瞬開いている
        os.replace(tmp, path)
        return True
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass
        return False


def note_launch(path, current_version, has_settings):
    """前回の版を読んで今回の版を記録し、更新直後の初回起動かを返す。
    起動のたびに（--autostart でも）呼ぶ。記録が古いままだと、後の手動起動を
    更新直後と取り違えるため。"""
    last = read_marker(path)
    after_update = launched_after_update(last, current_version, has_settings)
    cur = (current_version or "").strip()
    if cur and cur != "0.0.0" and last != cur:
        if not write_marker(path, cur):
            return False
    return after_update
