# -*- coding: utf-8 -*-
"""多重起動の防止と、起動済みインスタンスのウィンドウを前面に出す処理。

・acquire(): 名前付きミューテックスの「存在」で起動済みかを判定する。
  ミューテックスはプロセス終了（強制終了を含む）で OS が自動的に片付ける。
  wait_sec を指定すると、その秒数だけ先行インスタンスの終了を待つ
  （自動更新後の再起動で、旧版の終了が遅れても新版が起動を諦めないため）。
・show_existing(): 同じ exe パスで動いている別プロセスのメインウィンドウを
  表示して前面に出す（タスクトレイ格納中・最初から非表示で起動した場合も含む）。
  2 つ目を起動した人に「既に起動しています」と言うより、
  動いている方の画面を出す方が分かりやすいため。

標準ライブラリ + ctypes のみ。App Launcher の procmon.bring_to_front と同じ判定。
"""
import os
import sys
import time
import ctypes
from ctypes import wintypes

ERROR_ACCESS_DENIED = 5
ERROR_ALREADY_EXISTS = 183

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_u32 = ctypes.WinDLL("user32", use_last_error=True)

_k32.CreateMutexW.restype = wintypes.HANDLE
_k32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
_k32.CloseHandle.restype = wintypes.BOOL
_k32.CloseHandle.argtypes = [wintypes.HANDLE]

# 取得したミューテックスのハンドル（プロセス終了まで保持する）
_held = []


def _try_create(name):
    """(handle, 状態)。状態: ok / exists / denied / error"""
    h = _k32.CreateMutexW(None, False, name)
    err = ctypes.get_last_error()
    if not h:
        # ERROR_ACCESS_DENIED: 別セッション等が既に同名を保持していて開けない＝起動済み
        return None, ("denied" if err == ERROR_ACCESS_DENIED else "error")
    if err == ERROR_ALREADY_EXISTS:
        _k32.CloseHandle(h)
        return None, "exists"
    return h, "ok"


def acquire(mutex_name, wait_sec=0.0, _sleep=time.sleep, _now=time.monotonic):
    """多重起動ガードを取る。取れたら True、既に起動済みなら False。

    mutex_name: 例 "Global\\\\CloudPrinter_single_instance"
    wait_sec: 0 なら即判定。正の値なら先行インスタンスの終了をその秒数まで待つ。
    名前空間の権限など、判定そのものができない失敗では起動を妨げない（True）。
    """
    deadline = _now() + max(0.0, float(wait_sec))
    while True:
        h, st = _try_create(mutex_name)
        if st == "ok":
            _held.append(h)
            return True
        if st == "error":
            return True
        if _now() >= deadline:
            return False
        _sleep(0.5)


# ---------------------------------------------------------------------------
# 起動済みインスタンスのウィンドウを前面に出す
# ---------------------------------------------------------------------------
TH32CS_SNAPPROCESS = 0x00000002
INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
MAX_PATH_LONG = 32768


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", ctypes.c_wchar * 260),
    ]


_k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
_k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
_k32.Process32FirstW.restype = wintypes.BOOL
_k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
_k32.Process32NextW.restype = wintypes.BOOL
_k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
_k32.OpenProcess.restype = wintypes.HANDLE
_k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
_k32.QueryFullProcessImageNameW.argtypes = [
    wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]

_GW_OWNER = 4
_GWL_EXSTYLE = -20
_WS_EX_TOOLWINDOW = 0x00000080
_SW_SHOW = 5
_SW_RESTORE = 9
_WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

_u32.EnumWindows.restype = wintypes.BOOL
_u32.EnumWindows.argtypes = [_WNDENUMPROC, wintypes.LPARAM]
_u32.GetWindowThreadProcessId.restype = wintypes.DWORD
_u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
_u32.GetWindow.restype = wintypes.HWND
_u32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
_u32.GetWindowTextLengthW.restype = ctypes.c_int
_u32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
_u32.GetWindowLongW.restype = wintypes.LONG
_u32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
_u32.GetClassNameW.restype = ctypes.c_int
_u32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_u32.GetWindowRect.restype = wintypes.BOOL
_u32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
_u32.IsWindowVisible.restype = wintypes.BOOL
_u32.IsWindowVisible.argtypes = [wintypes.HWND]
_u32.IsIconic.restype = wintypes.BOOL
_u32.IsIconic.argtypes = [wintypes.HWND]
_u32.ShowWindow.restype = wintypes.BOOL
_u32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
_u32.SetForegroundWindow.restype = wintypes.BOOL
_u32.SetForegroundWindow.argtypes = [wintypes.HWND]

# メインウィンドウと紛らわしい内部ウィンドウ（タイトルを持つため見た目で区別できない）
_NOISE_CLASSES = {"ttkmonitorclass", "pyinstalleronefilehiddenwindow", "tclnotifier"}


def _pids_of(exe_path, exclude_pid=None):
    base = os.path.basename(exe_path).lower()
    want = os.path.normcase(os.path.normpath(exe_path))
    pids = set()
    snap = _k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == INVALID_HANDLE_VALUE:
        return pids
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = _k32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            pid = entry.th32ProcessID
            if pid != exclude_pid and entry.szExeFile.lower() == base:
                h = _k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
                if h:
                    try:
                        size = wintypes.DWORD(MAX_PATH_LONG)
                        buf = ctypes.create_unicode_buffer(size.value)
                        if _k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                            if os.path.normcase(os.path.normpath(buf.value)) == want:
                                pids.add(pid)
                    finally:
                        _k32.CloseHandle(h)
            ok = _k32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        _k32.CloseHandle(snap)
    return pids


def _main_window_of(pids):
    """(hwnd, visible, iconic) か None。"""
    candidates = []

    def _cb(hwnd, _lparam):
        pid = wintypes.DWORD()
        _u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value not in pids:
            return True
        if _u32.GetWindow(hwnd, _GW_OWNER):
            return True
        if _u32.GetWindowTextLengthW(hwnd) == 0:
            return True
        if _u32.GetWindowLongW(hwnd, _GWL_EXSTYLE) & _WS_EX_TOOLWINDOW:
            return True
        cls = ctypes.create_unicode_buffer(256)
        if _u32.GetClassNameW(hwnd, cls, 256) and cls.value.lower() in _NOISE_CLASSES:
            return True
        rect = wintypes.RECT()
        area = 0
        if _u32.GetWindowRect(hwnd, ctypes.byref(rect)):
            area = max(0, rect.right - rect.left) * max(0, rect.bottom - rect.top)
        candidates.append((bool(_u32.IsWindowVisible(hwnd)), area, hwnd,
                           bool(_u32.IsIconic(hwnd))))
        return True

    _u32.EnumWindows(_WNDENUMPROC(_cb), 0)
    if not candidates:
        return None
    visible, area, hwnd, iconic = max(candidates, key=lambda c: (c[0], c[1]))
    if not visible and area < 10000:
        return None
    return hwnd, visible, iconic


def show_existing(exe_path=None):
    """同じ exe で動いている別プロセスのメインウィンドウを表示・前面化する。

    exe_path 省略時は自分の exe（PyInstaller 版のみ。スクリプト実行時は
    python.exe が対象になってしまうため何もしない）。
    戻り値: 表示できたら True。
    """
    if exe_path is None:
        if not getattr(sys, "frozen", False):
            return False
        exe_path = sys.executable
    try:
        pids = _pids_of(exe_path, exclude_pid=os.getpid())
        if not pids:
            return False
        found = _main_window_of(pids)
        if not found:
            return False
        hwnd, visible, iconic = found
        if iconic:
            _u32.ShowWindow(hwnd, _SW_RESTORE)
        elif not visible:
            _u32.ShowWindow(hwnd, _SW_SHOW)
        _u32.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False


PROCESS_TERMINATE = 0x0001
SYNCHRONIZE = 0x00100000
RELAUNCH_ARG = "--relaunch"

_k32.TerminateProcess.restype = wintypes.BOOL
_k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
_k32.GetProcessTimes.restype = wintypes.BOOL
_k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
_k32.GetCurrentProcess.restype = wintypes.HANDLE
_k32.GetCurrentProcess.argtypes = []
_k32.WaitForSingleObject.restype = wintypes.DWORD
_k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]


def _creation_time(handle):
    """プロセスの作成時刻（FILETIME を 64bit 整数で）。取れなければ None。"""
    c, e, k, u = wintypes.FILETIME(), wintypes.FILETIME(), wintypes.FILETIME(), wintypes.FILETIME()
    if not _k32.GetProcessTimes(handle, ctypes.byref(c), ctypes.byref(e),
                                ctypes.byref(k), ctypes.byref(u)):
        return None
    return (c.dwHighDateTime << 32) | c.dwLowDateTime


def relaunch_arg():
    """更新用 bat から新版を起動する時に付ける引数。「止めてよい旧プロセス」を
    PID と作成時刻の組で特定する（PID が別プロセスに再利用されても一致しない）。
    PyInstaller onefile では自分（Python が動く子プロセス）が多重起動防止を持つので
    その PID を渡す。起動用の親プロセスは子の終了を待って自分で終わる。"""
    ct = _creation_time(_k32.GetCurrentProcess())
    if ct is None:
        return RELAUNCH_ARG          # 特定できない → 新版は誰も止めない（待って通知のみ）
    return f"{RELAUNCH_ARG}={os.getpid()}:{ct}"


def parse_relaunch(argv):
    """(--relaunch か, 止めてよい旧プロセス (pid, 作成時刻) または None)。
    旧版の bat が付ける「--relaunch」だけ・形式不正は (True, None)。"""
    relaunch, target = False, None
    for a in argv:
        if a == RELAUNCH_ARG:
            relaunch = True
        elif a.startswith(RELAUNCH_ARG + "="):
            relaunch = True
            try:
                pid_s, ct_s = a.split("=", 1)[1].split(":", 1)
                pid, ct = int(pid_s), int(ct_s)
                if pid > 0 and ct > 0:
                    target = (pid, ct)
            except ValueError:
                target = None
    return relaunch, target


def take_over(target, exe_path=None):
    """更新前の旧プロセス（target=(pid, 作成時刻)）だけを強制終了する。
    次の全部を満たす時だけ止める。1 つのハンドルで照合と終了を行う（PID 再利用の隙を作らない）:
      ・PID の作成時刻が一致（別プロセスに再利用された PID は一致しない）
      ・exe のフルパスが自分と一致（別の場所の同名 exe は巻き込まない）
      ・自分自身ではない
    ランチャー等から利用者が起動した正常なインスタンスは PID/作成時刻が違うので止めない。
    戻り値: 止めた数（0 か 1）。target 無し・スクリプト実行時は何もしない。"""
    if not target:
        return 0
    pid, ctime = target
    if pid == os.getpid():
        return 0
    if exe_path is None:
        if not getattr(sys, "frozen", False):
            return 0
        exe_path = sys.executable
    want = os.path.normcase(os.path.normpath(exe_path))
    h = _k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_TERMINATE | SYNCHRONIZE,
                         False, pid)
    if not h:
        return 0
    try:
        if _creation_time(h) != ctime:
            return 0
        size = wintypes.DWORD(MAX_PATH_LONG)
        buf = ctypes.create_unicode_buffer(size.value)
        if not _k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return 0
        if os.path.normcase(os.path.normpath(buf.value)) != want:
            return 0
        if not _k32.TerminateProcess(h, 1):
            return 0
        _k32.WaitForSingleObject(h, 5000)
        return 1
    finally:
        _k32.CloseHandle(h)


def acquire_for_relaunch(mutex_name, wait_sec, target=None, exe_path=None, title="",
                         _message=None):
    """自動更新後の再起動用。旧版の終了を wait_sec 待つ（その間に解放されれば引き継ぐ）。
    取れなければ、bat が指定した旧プロセス（target）に限って止めて引き継ぐ。
    それもできなければ画面で知らせて終了する（黙って終了しない）。
    戻り値: (取れたか, 止めた旧プロセス数)"""
    if acquire(mutex_name, wait_sec=wait_sec):
        return True, 0
    killed = take_over(target, exe_path)
    if killed and acquire(mutex_name, wait_sec=10):
        return True, killed
    (_message or message)(
        title or "更新後の起動",
        "更新後の新しいバージョンを起動できませんでした\n"
        "（同じソフトの別のプロセスが動いているため）。\n\n"
        "ソフトが動いていない場合は、タスクマネージャーで古いプロセスを終了するか\n"
        "PC を再起動してから、アプリランチャー（または exe）から起動し直してください。")
    return False, killed


def exit_watchdog(seconds=15.0):
    """mainloop を抜けた後に呼ぶ。残ったスレッド等で seconds 秒たっても
    プロセスが終わらなければ強制終了する（終了し損ねた旧プロセスが残り、
    多重起動防止を握ったままになるのを防ぐ）。"""
    import threading

    def _kill():
        time.sleep(seconds)
        os._exit(0)

    threading.Thread(target=_kill, daemon=True).start()


def message(title, text):
    """Tk を使わずに案内を出す（2 つ目のインスタンスは Tk を作らずに終わるため）。"""
    try:
        _u32.MessageBoxW(None, text, title, 0x40)
    except Exception:
        pass


_u32.MessageBoxW.restype = ctypes.c_int
_u32.MessageBoxW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT]
