# -*- coding: utf-8 -*-
"""スタートアップ登録の移行を実際の HKCU Run キーで確かめる（Windows 専用）。

実アプリの値名（NSIPSConverter）には一切触れない。テストごとに一意の値名を使い、
終わったら必ず削除する。python -m pytest tests
"""
import os
import sys
import uuid

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import nsips_converter as nc  # noqa: E402

winreg = pytest.importorskip("winreg")
RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
OWN = r"D:\TestOnly\NSIPS転記ツール\NSIPSConverter.exe"


@pytest.fixture
def test_value(monkeypatch):
    name = "ZZTEST_NSIPS_" + uuid.uuid4().hex[:12]
    assert name != "NSIPSConverter"
    monkeypatch.setattr(nc, "STARTUP_NAME", name)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", OWN)
    yield name
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN, 0, winreg.KEY_SET_VALUE) as k:
            winreg.DeleteValue(k, name)
    except OSError:
        pass
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN) as k:
        with pytest.raises(OSError):
            winreg.QueryValueEx(k, name)       # 後片付けを確認


def _write(name, value, typ=None):
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN, 0, winreg.KEY_SET_VALUE) as k:
        winreg.SetValueEx(k, name, 0, typ or winreg.REG_SZ, value)


def _read(name):
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN) as k:
        return winreg.QueryValueEx(k, name)


def test_old_registration_is_upgraded(test_value):
    _write(test_value, '"%s"' % OWN)
    msg = nc.migrate_startup_registration()
    assert msg
    assert _read(test_value) == ('"%s" --autostart' % OWN, winreg.REG_SZ)
    # 2 回目は何もしない（毎起動で書き換えない）
    assert nc.migrate_startup_registration() is None


def test_other_path_registration_untouched(test_value):
    other = r'"C:\Elsewhere\NSIPSConverter.exe"'
    _write(test_value, other)
    assert nc.migrate_startup_registration() is None
    assert _read(test_value)[0] == other


def test_no_registration_is_not_created(test_value):
    assert nc.migrate_startup_registration() is None
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN) as k:
        with pytest.raises(OSError):
            winreg.QueryValueEx(k, test_value)


def test_expand_sz_type_is_preserved(test_value):
    _write(test_value, '"%s"' % OWN, winreg.REG_EXPAND_SZ)
    nc.migrate_startup_registration()
    assert _read(test_value) == ('"%s" --autostart' % OWN, winreg.REG_EXPAND_SZ)


def test_set_startup_writes_autostart(test_value):
    nc.set_startup(True)
    assert _read(test_value)[0] == '"%s" --autostart' % OWN
    nc.set_startup(False)
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN) as k:
        with pytest.raises(OSError):
            winreg.QueryValueEx(k, test_value)
