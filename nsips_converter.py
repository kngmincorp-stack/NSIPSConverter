# -*- coding: utf-8 -*-
"""
NSIPS TXT → CSV 転記ツール
------------------------------------
レセコン(NSIPS)が出力するTXTファイルを監視し、新しいTXTが出来たら
内容を抽出して、元TXTと同名の .csv として出力フォルダへ保存する常駐GUIツール。

・処理済みTXTはファイル名で記録し、監視再開・再起動後も再処理しない
・Windowsスタートアップ登録チェックボックス（--autostart = ウィンドウを出さずに監視開始）
・×で閉じても監視は続く（完全終了は［終了］ボタン）。多重起動防止
・パッチ更新システム(GitHub Releasesベース自動更新) / 更新履歴表示
依存: 標準ライブラリのみ (openpyxl不要)
"""

import os
import re
import sys
import csv
import json
import ssl
import threading
import traceback
import datetime
import tempfile
import time
import subprocess
import urllib.request

import tkinter as tk
from tkinter import ttk, filedialog, messagebox, scrolledtext

try:
    import winreg  # Windows のみ
except ImportError:
    winreg = None

if os.name == "nt":
    # 多重起動防止・起動済みウィンドウの前面化。Windows では必須なので、同梱漏れ等で
    # 読めない時は黙ってガード無しで動かさず、起動時にエラーとして気づけるようにする
    import instance_guard
else:
    instance_guard = None

import update_launch   # 更新直後の起動を見分ける（ウィンドウを出さずに起動するため）

# ---------------------------------------------------------------------------
# パス解決 (PyInstaller onefile / スクリプト 両対応)
# ---------------------------------------------------------------------------
def base_dir():
    """設定を置く永続ディレクトリ(= exe/スクリプトのある場所)。"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def resource_path(name):
    """同梱リソース(VERSION/CHANGELOG)のパス。"""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        p = os.path.join(sys._MEIPASS, name)
        if os.path.exists(p):
            return p
    return os.path.join(base_dir(), name)


BASE_DIR      = base_dir()
CONFIG_PATH   = os.path.join(BASE_DIR, "config.json")
POLL_INTERVAL = 3.0                    # 監視ポーリング間隔(秒)
CSV_ENCODING  = "cp932"                # 出力CSVの文字コード (Shift-JIS)

# Windows スタートアップ登録
STARTUP_KEY   = r"Software\Microsoft\Windows\CurrentVersion\Run"
STARTUP_NAME  = "NSIPSConverter"
AUTOSTART_ARG = "--autostart"          # スタートアップ起動 = ウィンドウを出さずに監視開始
RELAUNCH_ARG  = "--relaunch"           # 自動更新後の再起動（旧版の終了を待ってから起動）

# 多重起動防止（同じ TXT を 2 つのプロセスで処理しないため）
MUTEX_NAME    = "Global\\NSIPSConverter_single_instance"
RELAUNCH_WAIT_SEC = 60

# スタートアップ起動時、フォルダ（ネットワークドライブ等）が見えるまで再確認する
AUTOSTART_RETRY_SEC = 10
# この回数（=約2分）待っても監視を始められなければウィンドウを出して知らせる
AUTOSTART_SHOW_AFTER = 12

# GitHub Releases 自動更新
GITHUB_REPO   = "kngmincorp-stack/NSIPSConverter"
API_URL       = "https://api.github.com/repos/%s/releases/latest" % GITHUB_REPO
EXE_NAME      = "NSIPSConverter.exe"   # リリース資産 / 実行ファイル名
UPDATE_TIMEOUT = 15
# 自動更新: 画面表示中・TXT 処理中は適用を待ち、この間隔で再確認する
AUTO_UPDATE_RETRY_MS = 30 * 1000
DOWNLOAD_TIMEOUT = 60                  # ダウンロードの通信待ち（秒）
MIN_EXE_BYTES = 1000000                # これより小さい「exe」は壊れている（エラーページ等）
UPDATE_TMP_PREFIX = "nsips_update_"
# 自動更新のやり直しループの歯止め（適用を試みた版・回数）
ATTEMPT_PATH = os.path.join(BASE_DIR, update_launch.ATTEMPT_NAME)

try:
    import certifi
    _SSL_CTX = ssl.create_default_context(cafile=certifi.where())
except Exception:
    try:
        _SSL_CTX = ssl.create_default_context()
    except Exception:
        _SSL_CTX = ssl._create_unverified_context()


def read_version():
    for p in (resource_path("VERSION"), os.path.join(BASE_DIR, "VERSION")):
        try:
            with open(p, encoding="utf-8") as f:
                t = f.read().strip()
            if t:
                return t
        except OSError:
            continue
    return "0.0.0"


APP_VERSION = read_version()


def read_changelog():
    for p in (resource_path("CHANGELOG.md"), os.path.join(BASE_DIR, "CHANGELOG.md")):
        try:
            with open(p, encoding="utf-8") as f:
                t = f.read().strip()
            if t:
                return t
        except OSError:
            continue
    return "更新履歴ファイル (CHANGELOG.md) が見つかりませんでした。"


def compare_versions(a, b):
    def parts(v):
        out = []
        for x in v.split("."):
            try:
                out.append(int(x))
            except ValueError:
                out.append(0)
        return out
    pa, pb = parts(a), parts(b)
    for x, y in zip(pa, pb):
        if x != y:
            return x - y
    return len(pa) - len(pb)


# ---------------------------------------------------------------------------
# TXT 解析
# ---------------------------------------------------------------------------
def _fmt_date(s):
    """'20260630' → '2026/06/30'。8桁でなければそのまま返す。"""
    s = (s or "").strip()
    if len(s) == 8 and s.isdigit():
        return "%s/%s/%s" % (s[0:4], s[4:6], s[6:8])
    return s


def parse_txt(path):
    """
    NSIPS TXT を解析して転記用 dict を返す。解析不可なら ValueError。

    「1,」行 = 患者情報 (固定位置)
        [1]患者番号 [2]カナ氏名 [3]漢字氏名 [4]性別(1男/2女) [5]生年月日8桁
        [6]郵便番号 [7]住所 → 出力しない(飛ばす)
        [14]保険者番号 [16]記号 [17]番号 [18]本人家族(1本人/2家族) [-1]枝番(行末)
    「2,」行 = 調剤情報
        [4]調剤(来局)日8桁。複数あれば最新を最終来局日とする。
    """
    with open(path, encoding="cp932") as f:
        text = f.read()

    row1 = None
    visit_dates = []
    for line in text.splitlines():
        cols = line.split(",")
        if not cols:
            continue
        rt = cols[0]
        if rt == "1" and row1 is None:
            row1 = cols
        elif rt == "2":
            if len(cols) > 4:
                d = cols[4].strip()
                if len(d) == 8 and d.isdigit():
                    visit_dates.append(d)

    if row1 is None or len(row1) < 19:
        raise ValueError("患者情報(『1,』行)が見つからないか項目が不足しています")

    def g(i):
        return row1[i].strip() if i < len(row1) else ""

    sex = {"1": "男", "2": "女"}.get(g(4), g(4))
    honke = {"1": "本人", "2": "家族"}.get(g(18), g(18))

    edaban = ""
    for v in reversed(row1):
        if v.strip() != "":
            edaban = v.strip()
            break

    last_visit = max(visit_dates) if visit_dates else ""

    return {
        "患者番号":   g(1),
        "カナ氏名":   g(2),
        "漢字氏名":   g(3),
        "生年月日":   _fmt_date(g(5)),
        "性別":       sex,
        "保険者番号": g(14),
        "記号":       g(16),
        "番号":       g(17),
        "枝番":       edaban,
        "本/家":      honke,
        "最終来局日": _fmt_date(last_visit),
    }


# 出力CSVの列順(=見本Excelの列順)
CSV_COLUMNS = [
    "患者番号", "カナ氏名", "漢字氏名", "生年月日", "性別", "保険者番号",
    "記号", "番号", "枝番", "本/家", "最終来局日",
]


def write_csv(data, out_path):
    """1患者分を見出し付きCSV(Shift-JIS)で出力。"""
    with open(out_path, "w", encoding=CSV_ENCODING, newline="", errors="replace") as f:
        w = csv.writer(f)
        w.writerow(CSV_COLUMNS)
        w.writerow([data.get(k, "") for k in CSV_COLUMNS])


# ---------------------------------------------------------------------------
# 設定
# ---------------------------------------------------------------------------
DEFAULT_CONFIG = {
    "watch_folder": "",
    "output_folder": "",
    "processed": [],           # 処理済みTXTのファイル名リスト
    "last_seen_version": "",
}


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, encoding="utf-8") as f:
                cfg.update(json.load(f))
        except Exception:
            pass
    return cfg


def save_config(cfg):
    """一時ファイルに書いてから置き換える（書き込み途中で落ちても config.json を壊さない）。"""
    tmp = CONFIG_PATH + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        # ウイルス対策・バックアップ等が config.json を一瞬開いていると置き換えに
        # 失敗する（Windows）。短く再試行して、保存が黙って失われるのを防ぐ
        for i in range(20):
            try:
                os.replace(tmp, CONFIG_PATH)
                return True
            except PermissionError:
                import time
                time.sleep(0.05)
        os.replace(tmp, CONFIG_PATH)
        return True
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        return False


# ---------------------------------------------------------------------------
# Windows スタートアップ登録
# ---------------------------------------------------------------------------
def startup_enabled():
    if winreg is None:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, STARTUP_KEY) as k:
            val, _ = winreg.QueryValueEx(k, STARTUP_NAME)
            return bool(val)
    except OSError:
        return False


def startup_command(exe):
    """スタートアップに登録するコマンド。--autostart でウィンドウを出さずに起動する。"""
    return '"%s" %s' % (exe, AUTOSTART_ARG)


def set_startup(enable):
    """スタートアップ登録/解除。frozen(exe)時のみ意味を持つ。"""
    if winreg is None:
        raise OSError("Windows 以外では利用できません")
    exe = sys.executable
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, STARTUP_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if enable:
            winreg.SetValueEx(k, STARTUP_NAME, 0, winreg.REG_SZ, startup_command(exe))
        else:
            try:
                winreg.DeleteValue(k, STARTUP_NAME)
            except OSError:
                pass


_UNQUOTED_EXE = re.compile(r"(?i)^(.+?\.exe)(?=\s|$)")


def split_run_command(cmd):
    """Run キーのコマンド文字列を (exe パス, 引数文字列) に分ける。解釈できなければ None。"""
    if not isinstance(cmd, str):
        return None
    s = cmd.strip()
    if not s:
        return None
    if s.startswith('"'):
        end = s.find('"', 1)
        if end <= 1:
            return None
        exe, rest = s[1:end], s[end + 1:]
        if rest and not rest[0].isspace():
            return None     # "a"b のような曖昧な形は触らない
    else:
        m = _UNQUOTED_EXE.match(s)
        if not m:
            return None
        exe, rest = m.group(1), s[m.end():]
    return exe, rest.strip()


def _same_path(a, b):
    try:
        return os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))
    except Exception:
        return False


def migrated_run_command(cmd, own_exe):
    """v1.1.0 以前の登録（引数なしで自分の exe を指す）なら --autostart 付きの新しい
    コマンドを返す。書き換え不要・書き換えてはいけない場合は None。

    ・別の場所の exe を指す登録は触らない（別フォルダのコピー・他 PC 由来の登録を壊さない）
    ・既に引数がある登録は触らない（--autostart 済み、または利用者が手で変えたもの）
    ・exe パスの文字列は登録済みのものをそのまま使い、引数を足すだけにする
    """
    parts = split_run_command(cmd)
    if parts is None:
        return None
    exe, args = parts
    if args:
        return None
    if not own_exe or not _same_path(exe, own_exe):
        return None
    return startup_command(exe)


def migrate_startup_registration():
    """既存のスタートアップ登録（引数なし）を --autostart 付きへ自己修復する。
    登録が無い PC には何も書かない。戻り値: ログ用の説明文（変更なしは None）。"""
    if winreg is None or not getattr(sys, "frozen", False):
        return None
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, STARTUP_KEY) as k:
            cur, typ = winreg.QueryValueEx(k, STARTUP_NAME)
    except OSError:
        return None     # 未登録 → 何もしない
    if typ not in (winreg.REG_SZ, winreg.REG_EXPAND_SZ):
        return None
    new = migrated_run_command(cur, sys.executable)
    if not new or new == cur:
        return None
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, STARTUP_KEY, 0, winreg.KEY_SET_VALUE) as k:
        winreg.SetValueEx(k, STARTUP_NAME, 0, typ, new)
    return "スタートアップ登録を更新しました（PC起動時はウィンドウを出さずに監視します）"


# ---------------------------------------------------------------------------
# 自動更新 (GitHub Releases / 単一exe置換)
# ---------------------------------------------------------------------------
class Updater:
    def __init__(self, app):
        self.app = app
        self._latest = None
        self._url = None
        self._size = None           # GitHub API の asset size
        self._digest = None         # GitHub API の asset digest（"sha256:..."、無い場合あり）
        self._busy = False          # ダウンロード中
        self._auto = False          # 起動時の自動更新（画面を閉じている時だけ適用）
        self._prepared = None       # (new_exe, tmp_dir, 大きさ, 準備した時刻) 適用待ちの新版
        self._wait_reason = None
        self.blocked_target = None  # 自動適用をやめている版（やり直しが続いた）

    def check_async(self, silent=True):
        threading.Thread(target=self._check, args=(silent,), daemon=True).start()

    def _check(self, silent):
        try:
            req = urllib.request.Request(
                API_URL, headers={"Accept": "application/vnd.github.v3+json"})
            with urllib.request.urlopen(req, timeout=UPDATE_TIMEOUT, context=_SSL_CTX) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            remote = str(data.get("tag_name", "")).lstrip("v")
            url = size = digest = None
            for a in data.get("assets", []):
                n = a.get("name", "")
                if isinstance(n, str) and n.lower().endswith(".exe"):
                    url = a.get("browser_download_url")
                    size = a.get("size")
                    digest = a.get("digest")
                    break
            self.app.after(0, lambda: self._done(remote, url, silent, size, digest))
        except Exception as e:
            # e は except を抜けると消えるので既定引数で束縛する（NameError 防止）
            self.app.after(0, lambda e=e: self._fail(e, silent))

    def _fail(self, e, silent):
        if not silent:
            self.app.log("更新チェック失敗: %s" % e)

    def _done(self, remote, url, silent, size=None, digest=None):
        if not remote:
            if not silent:
                self.app.log("リリース情報が取得できませんでした")
            return
        if compare_versions(remote, APP_VERSION) > 0 and url:
            self._latest, self._url = remote, url
            self._size, self._digest = size, digest
            self.app.log("新しいバージョン v%s が利用可能です（現在 v%s）" % (remote, APP_VERSION))
            if silent:
                if not update_launch.auto_allowed(self.blocked_target, remote):
                    self.app.log(update_launch.blocked_message(remote))
                    return
                self._start_auto()      # 起動時の自動チェック: ダイアログを出さない
            else:
                self._ask()             # ［更新を確認］: 確認してから
        elif not silent:
            self.app.log("最新版です (v%s)" % APP_VERSION)

    def _start_auto(self):
        """起動時の自動更新。確認ダイアログを出さない。画面を閉じているときに裏で
        ダウンロードし、TXT を処理していなければ適用する（更新中のコンソールも、
        更新後の画面も出さない）。画面を出したままの PC では、閉じるまでダウンロードしない。"""
        if self._busy or self._prepared or not self._url:
            return
        if not getattr(sys, "frozen", False):
            self.app.log("※開発モードのため自動更新はスキップします（exe版で有効）")
            return
        if not update_launch.attempt_writable(ATTEMPT_PATH):
            # 適用の記録を書けないと、失敗が続いても止められない。ダウンロードもしない
            self.app.log("更新の記録を保存できない場所のため、自動更新はしません"
                         "（［更新を確認］で手動更新できます）。")
            return
        self._auto = True
        self.app.log("画面を閉じていて TXT を処理していないときに、自動で更新します。")
        self._auto_tick()

    def _auto_tick(self):
        """自動更新: 画面が閉じられるのを待ってからダウンロードを始める（主スレッド）。"""
        if not self._auto or self._busy or self._prepared or self.app._quitting:
            return
        if not self.app.is_hidden():
            self._note_wait("画面を表示している")
            self.app.after(AUTO_UPDATE_RETRY_MS, self._auto_tick)
            return
        self._busy = True
        self.app.log("更新をダウンロードしています…")
        threading.Thread(target=self._apply, daemon=True).start()

    def _ask(self):
        if not (self._url and self._latest):
            return
        if not getattr(sys, "frozen", False):
            self.app.log("※開発モードのため自動更新はスキップします（exe版で有効）")
            return
        ok = messagebox.askyesno(
            "更新",
            "v%s に更新しますか？\n現在: v%s\n\n更新するとアプリが自動的に再起動されます。"
            % (self._latest, APP_VERSION))
        if not ok:
            self.app.log("更新をキャンセルしました")
            return
        # 自動更新が適用待ち・ダウンロード中なら、それを手動の更新として今すぐ適用する
        self._auto = False
        if self._prepared:
            self._finish()
            return
        if self._busy:
            self.app.log("更新をダウンロード中です。完了したら適用します。")
            return
        self.app.log("ダウンロード中…")
        self._busy = True
        threading.Thread(target=self._apply, daemon=True).start()

    def _apply(self):
        """新版をダウンロードして検証する（適用はしない）。
        大きさ（Content-Length・公開情報）・先頭 MZ・公開情報の sha256 を確かめる。"""
        import hashlib
        import shutil
        tmp_dir = None
        try:
            tmp_dir = tempfile.mkdtemp(prefix=UPDATE_TMP_PREFIX)
            new_exe = os.path.join(tmp_dir, EXE_NAME)
            h = hashlib.sha256()
            expected = None
            with urllib.request.urlopen(self._url, timeout=DOWNLOAD_TIMEOUT,
                                        context=_SSL_CTX) as resp, open(new_exe, "wb") as f:
                cl = resp.headers.get("Content-Length")
                if cl and cl.isdigit():
                    expected = int(cl)
                while True:
                    chunk = resp.read(1024 * 256)
                    if not chunk:
                        break
                    h.update(chunk)
                    f.write(chunk)
                f.flush()
                os.fsync(f.fileno())
            update_launch.verify_download(new_exe, h.hexdigest(), expected, self._size,
                                          self._digest, require_exe=True,
                                          min_size=MIN_EXE_BYTES)
            size = os.path.getsize(new_exe)
            self.app.after(0, lambda: self._ready(new_exe, tmp_dir, size))
        except Exception as e:
            if tmp_dir:
                shutil.rmtree(tmp_dir, ignore_errors=True)
            # 旧版のまま動き続けるので画面は出さない（自動更新は次回起動時に再試行）
            self.app.after(0, lambda e=e: self._download_failed(e))

    def _download_failed(self, e):
        self._busy = False
        self.app.log("更新エラー: %s" % e)

    def _ready(self, new_exe, tmp_dir, size):
        self._busy = False
        self.app.log("ダウンロード完了。")
        self._prepared = (new_exe, tmp_dir, size, time.time())
        self._finish()

    def _prepared_ok(self):
        """適用直前の確認: 準備物が残っていて、大きさが変わっておらず、古すぎないか。"""
        new_exe, _tmp, size, at = self._prepared
        if not update_launch.prepared_is_fresh(at):
            return False
        try:
            if os.path.getsize(new_exe) != size:
                return False
            with open(new_exe, "rb") as f:
                return f.read(2) == b"MZ"
        except OSError:
            return False

    def _discard_prepared(self, msg=None):
        import shutil
        tmp_dir = self._prepared[1]
        self._prepared = None
        shutil.rmtree(tmp_dir, ignore_errors=True)
        if msg:
            self.app.log(msg)

    def _note_wait(self, why):
        if why == self._wait_reason:
            return
        self._wait_reason = why
        if why == "画面を表示している":
            self.app.log("新しい版があります。画面を閉じると自動で更新します"
                         "（今すぐ更新するには［更新を確認］）。")
        else:
            self.app.log("更新の準備ができました。%sのため、終わりしだい適用します。" % why)

    def _finish(self):
        """適用待ちの新版を、適用してよい状態になったら適用する（主スレッド）。
        TXT 処理のロックを判定と同時に取り、終了まで持ち続ける（判定後の処理開始を防ぐ）。"""
        if not self._prepared or self.app._quitting:
            return
        if not self._prepared_ok():
            if not update_launch.prepared_is_fresh(self._prepared[3]):
                # 24 時間を超えた準備物だけ取り直す（その間に新しい版が出ているかもしれない）
                self._discard_prepared("ダウンロード済みの更新が古くなったため破棄しました。取り直します。")
                if self._auto:
                    self.app.after(AUTO_UPDATE_RETRY_MS, self._auto_tick)
                else:
                    self._busy = True
                    threading.Thread(target=self._apply, daemon=True).start()
                return
            # 準備した直後なのにファイルが消えた・変わった: 取り直しても同じになり得るので、
            # この起動中の更新は打ち切る（繰り返しダウンロードしない）
            self._auto = False
            self._discard_prepared("ダウンロードした更新ファイルが消えたか変わったため、今回の起動中の"
                                   "更新を中止しました（次回の起動時にもう一度確認します）。")
            return
        if self._auto and not self.app.is_hidden():
            # 自動更新は画面を見ている人の前で再起動しない
            self._note_wait("画面を表示している")
            self.app.after(AUTO_UPDATE_RETRY_MS, self._finish)
            return
        if not self.app.try_hold_idle():
            self._note_wait("TXT の処理中")
            self.app.after(AUTO_UPDATE_RETRY_MS, self._finish)
            return
        new_exe, tmp_dir, _size, _at = self._prepared
        # やり直しループの歯止め: 適用を試みた版・回数を先に記録する。記録できないときは
        # 自動では適用しない（失敗が続いても止められないため）
        if not update_launch.record_attempt(ATTEMPT_PATH, self._latest) and self._auto:
            self.app.release_idle()
            self._auto = False
            self._discard_prepared("更新の記録を保存できないため、自動更新を中止しました"
                                   "（［更新を確認］で手動更新できます）。")
            return
        self.app.log("更新を適用します…")
        try:
            self._swap(new_exe, tmp_dir)
        except Exception as e:
            # bat を作る前の想定外の例外でも、ロックを必ず放して監視を続ける
            import shutil
            self._busy = False
            self._prepared = None
            self.app.release_idle()
            shutil.rmtree(tmp_dir, ignore_errors=True)
            self.app.log("更新の適用を開始できませんでした: %s" % e)

    def _swap(self, new_exe, tmp_dir):
        cur_exe = sys.executable
        log_path = os.path.join(BASE_DIR, "update_error.log")
        backup = cur_exe + ".update_bak"
        ul = update_launch
        # 再起動後も今と同じ見え方にする（非表示で動いていたら非表示のまま）。
        # --relaunch: 旧版の終了が遅れても多重起動防止で起動を諦めないよう待つ
        # --relaunch=<自分の PID>:<作成時刻>: 新版が「止めてよい旧プロセス」を特定するため
        # （onefile では自分＝Python が動く子プロセスが多重起動防止を持つのでこの PID）
        relaunch_args = instance_guard.relaunch_arg() if instance_guard else RELAUNCH_ARG
        if self.app.is_hidden():
            relaunch_args += " " + AUTOSTART_ARG
        start = 'start "" "%s" %s' % (cur_exe, relaunch_args)
        lines = ["@echo off", "chcp 65001 > nul"]
        # onefile の旧プロセスが伝える PyInstaller の変数を消す。残っていると新しい exe が
        # 「Security validation failure: parent process has different executable!」で起動しない
        lines += ul.bat_env_clear_lines()
        lines += [
            "echo NSIPS Converter を更新中...",
            '"%s" /t 3 /nobreak > nul' % ul.TIMEOUT,
            '"%s" /F /IM "%s" > nul 2>&1' % (ul.TASKKILL, EXE_NAME),
            '"%s" /t 2 /nobreak > nul' % ul.TIMEOUT,
            # 置き換えに失敗したとき戻せるよう、旧 exe を退避する（退避できなければ触らない）
            'copy /y "%s" "%s" > nul' % (cur_exe, backup),
            "if errorlevel 1 goto nobackup",
            # 終了直後は exe がまだ掴まれていることがあるので、置き換えを再試行する
            "set /a tries=0",
            ":retry",
            'copy /y "%s" "%s" > nul' % (new_exe, cur_exe),
            "if not errorlevel 1 goto copied",
            "set /a tries+=1",
            "if %tries% GEQ 30 goto failed",
            '"%s" /t 2 /nobreak > nul' % ul.TIMEOUT,
            "goto retry",
            ":failed",
            # 置き換えできなかった: 旧 exe に戻して旧版のまま起動し直す（止まったままにしない）
            'copy /y "%s" "%s" > nul' % (backup, cur_exe),
            'echo [ERROR] copy failed > "%s"' % log_path,
            start,
            'del "%s" 2> nul' % backup,
            'rmdir /s /q "%s" 2> nul' % tmp_dir,
            "exit /b 1",
            ":nobackup",
            'echo [ERROR] backup failed > "%s"' % log_path,
            start,
            'rmdir /s /q "%s" 2> nul' % tmp_dir,
            "exit /b 1",
            ":copied",
            # 起動してから一時フォルダを消す。この bat 自身が一時フォルダの中にあるので、
            # 先に消すと次の行を読めずに bat が終わり、新版が起動しない（v1.2.0 までの不具合）
            start,
            'del "%s" 2> nul' % backup,
            'rmdir /s /q "%s" 2> nul' % tmp_dir,
        ]
        bat = os.path.join(tmp_dir, "apply_update.bat")
        try:
            with open(bat, "w", encoding="utf-8") as f:
                f.write("\r\n".join(lines) + "\r\n")
            # 入れ替え用のコンソール画面は出さない（CREATE_NO_WINDOW でも timeout 等は動く）。
            # PyInstaller の変数を除いた環境で起動する（bat 内の set と二重の対策）
            subprocess.Popen(["cmd", "/c", bat],
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                             env=ul.clean_env())
        except Exception as e:
            # どんな例外でも TXT 処理のロックを必ず放す（持ったままだと監視が黙って止まる）
            import shutil
            self._busy = False
            self._prepared = None
            self.app.release_idle()
            shutil.rmtree(tmp_dir, ignore_errors=True)
            self.app.log("更新の起動に失敗: %s" % e)
            return
        self.app.quit_app()


# ---------------------------------------------------------------------------
# GUI アプリ
# ---------------------------------------------------------------------------
class App:
    def __init__(self, root, autostart=False):
        self.root = root
        self.autostart = autostart          # スタートアップ起動（ウィンドウを出さずに開始）
        self._autostart_tries = 0
        self._pending_changelog = None      # 非表示起動中は更新履歴を表示時まで保留
        self._quitting = False
        self.cfg = load_config()
        self.processed = set(self.cfg.get("processed", []))
        self._persist_lock = threading.RLock()   # cfg / processed / config.json の保存を直列化
        self._scan_lock = threading.Lock()       # TXT 処理中（自動更新はこの間待つ）
        self._holding_scan_lock = False          # 自動更新の適用のために持っている
        self._seen_version_saved = True          # 今回の版を設定に記録できたか
        self.monitoring = False
        self._stop_evt = threading.Event()
        self.updater = Updater(self)

        root.title("NSIPS TXT → CSV 転記ツール  v%s" % APP_VERSION)
        root.geometry("790x580")
        root.minsize(700, 500)
        pad = {"padx": 6, "pady": 4}

        # 監視元フォルダ
        frm_w = ttk.LabelFrame(root, text="監視元フォルダ (NSIPS TXT出力先)")
        frm_w.pack(fill="x", **pad)
        self.var_watch = tk.StringVar(value=self.cfg.get("watch_folder", ""))
        ttk.Entry(frm_w, textvariable=self.var_watch).pack(side="left", fill="x", expand=True, padx=6, pady=6)
        ttk.Button(frm_w, text="参照…", command=self.pick_watch).pack(side="left", padx=3)
        ttk.Button(frm_w, text="開く", command=lambda: self.open_folder(self.var_watch.get())).pack(side="left", padx=3, pady=6)

        # 出力先フォルダ
        frm_o = ttk.LabelFrame(root, text="出力先フォルダ (CSV保存先)")
        frm_o.pack(fill="x", **pad)
        self.var_out = tk.StringVar(value=self.cfg.get("output_folder", ""))
        ttk.Entry(frm_o, textvariable=self.var_out).pack(side="left", fill="x", expand=True, padx=6, pady=6)
        ttk.Button(frm_o, text="参照…", command=self.pick_out).pack(side="left", padx=3)
        ttk.Button(frm_o, text="開く", command=lambda: self.open_folder(self.var_out.get())).pack(side="left", padx=3, pady=6)

        # 操作ボタン
        frm_b = ttk.Frame(root)
        frm_b.pack(fill="x", **pad)
        self.btn_toggle = ttk.Button(frm_b, text="監視開始", command=self.toggle_monitor)
        self.btn_toggle.pack(side="left", padx=4)
        ttk.Button(frm_b, text="今すぐ全処理", command=self.process_all_now).pack(side="left", padx=4)
        ttk.Button(frm_b, text="処理済み履歴クリア", command=self.clear_processed).pack(side="left", padx=4)
        self.lbl_status = ttk.Label(frm_b, text="停止中", foreground="#a00")
        self.lbl_status.pack(side="right", padx=8)

        # オプション行(スタートアップ登録)
        frm_s = ttk.Frame(root)
        frm_s.pack(fill="x", **pad)
        self.var_startup = tk.BooleanVar(value=startup_enabled())
        self.cb_startup = ttk.Checkbutton(
            frm_s, text="Windowsスタートアップに登録（PC起動時に自動で立ち上げる）",
            variable=self.var_startup, command=self.toggle_startup)
        self.cb_startup.pack(side="left", padx=4)
        if not getattr(sys, "frozen", False):
            self.cb_startup.configure(state="disabled")
            ttk.Label(frm_s, text="(exe版で有効)", foreground="#999").pack(side="left")

        # 更新・履歴ボタン
        frm_u = ttk.Frame(root)
        frm_u.pack(fill="x", **pad)
        ttk.Button(frm_u, text="更新履歴", command=self.show_changelog).pack(side="left", padx=4)
        ttk.Button(frm_u, text="更新を確認", command=lambda: self.updater.check_async(silent=False)).pack(side="left", padx=4)
        ttk.Button(frm_u, text="終了", command=self.quit_app).pack(side="right", padx=4)
        ttk.Label(frm_u, text="バージョン v%s" % APP_VERSION, foreground="#666").pack(side="right", padx=8)
        ttk.Label(root, text="×で閉じても監視は続きます（アプリランチャーのパネルで再表示）。"
                             "完全に止めるときは［終了］を押してください。",
                  foreground="#666").pack(anchor="w", padx=10)

        # ログ
        frm_l = ttk.LabelFrame(root, text="ログ")
        frm_l.pack(fill="both", expand=True, **pad)
        self.log_box = scrolledtext.ScrolledText(frm_l, height=12, state="disabled", wrap="word")
        self.log_box.pack(fill="both", expand=True, padx=6, pady=6)

        root.protocol("WM_DELETE_WINDOW", self.on_close)
        # ウィンドウが表示された時（ランチャーからの表示を含む）に保留中の更新履歴を出す
        root.bind("<Map>", self._on_map, add="+")
        self.log("ツールを起動しました。 (v%s)%s" % (
            APP_VERSION, "  ※スタートアップ起動（ウィンドウ非表示）" if autostart else ""))
        self._report_update_failure()
        self._startup_update_housekeeping()
        try:
            msg = migrate_startup_registration()
            if msg:
                self.log(msg)
        except OSError as e:
            self.log("スタートアップ登録の更新に失敗: %s" % e)

        self.maybe_show_changelog_on_update()
        self.updater.check_async(silent=True)
        # フォルダが設定済みなら自動で監視開始(スタートアップ起動時も無操作で稼働)
        self.root.after(500, self.auto_start_if_ready)

    def is_hidden(self):
        try:
            return self.root.state() == "withdrawn"
        except tk.TclError:
            return False

    def _report_update_failure(self):
        """前回の更新で exe を置き換えられなかった（旧版のまま再起動した）ことをログに出す。
        旧版のまま監視は続いているので画面は出さない（次回起動時に更新を再試行する）。"""
        path = os.path.join(BASE_DIR, "update_error.log")
        if not os.path.isfile(path):
            return
        self.log("⚠ 前回の更新を適用できませんでした（今の版のまま動いています）。"
                 "次回の起動時にもう一度更新します。")
        try:
            os.replace(path, os.path.join(BASE_DIR, "update_error_reported.log"))
        except OSError:
            pass

    def is_idle(self):
        """TXT の処理中でないか（自動更新の適用はこの間待つ）。"""
        return not self._scan_lock.locked()

    def try_hold_idle(self):
        """TXT 処理のロックを待たずに取る。取れたら True（更新で終了するまで持ち続ける。
        判定と終了の間に新しい TXT 処理が始まらないように）。"""
        if self._holding_scan_lock:
            return True
        if self._scan_lock.acquire(blocking=False):
            self._holding_scan_lock = True
            return True
        return False

    def release_idle(self):
        if self._holding_scan_lock:
            self._holding_scan_lock = False
            self._scan_lock.release()

    def _startup_update_housekeeping(self):
        """前のプロセスが残した更新用一時フォルダを消し、自動更新のやり直しが続いていないかを
        確かめる（続いていれば自動適用をやめ、1 度だけ画面で知らせる）。"""
        try:
            update_launch.cleanup_stale_dirs(UPDATE_TMP_PREFIX)
        except Exception:
            pass
        blocked, notify = update_launch.check_attempt(ATTEMPT_PATH, APP_VERSION)
        self.updater.blocked_target = blocked
        if blocked:
            self.log(update_launch.blocked_message(blocked))
            if notify:
                self.root.after(2000, self.show_window)

    def show_window(self):
        self.root.deiconify()
        self.root.lift()
        try:
            self.root.focus_force()
        except tk.TclError:
            pass

    def _on_map(self, event):
        if event.widget is not self.root or not self._pending_changelog:
            return
        text, title = self._pending_changelog
        self._pending_changelog = None
        self.root.after(200, lambda: self._changelog_window(text, title))

    def _folders_ready(self):
        return bool(self.var_watch.get() and os.path.isdir(self.var_watch.get())
                    and self.var_out.get() and os.path.isdir(self.var_out.get()))

    def auto_start_if_ready(self):
        if self.monitoring or self._quitting:
            return
        if self._folders_ready():
            self.log("設定済みフォルダを検出。自動で監視を開始します。")
            self.start_monitor()
            return
        if not self.autostart:
            return
        if not self.var_watch.get().strip() or not self.var_out.get().strip():
            # フォルダが未設定: 待っても直らないので、すぐウィンドウを出して知らせる
            self.log("⚠ 監視元/出力先フォルダが未設定のため、自動で監視を開始できません。")
            if self.is_hidden():
                self.show_window()
            return
        # スタートアップ起動: PC 起動直後はネットワークドライブの接続が遅れることがあるので
        # 見えるまで再確認する。しばらく待っても始められなければウィンドウを出して知らせる
        # （非表示のまま止まっていることに誰も気づかない、を防ぐ）。
        self._autostart_tries += 1
        if self._autostart_tries == 1:
            self.log("監視元/出力先フォルダが見つからないため、%d秒ごとに再確認します。"
                     % AUTOSTART_RETRY_SEC)
        if self._autostart_tries == AUTOSTART_SHOW_AFTER:
            self.log("⚠ 自動起動で監視を開始できていません。フォルダの設定を確認してください。")
            if self.is_hidden():
                self.show_window()
        self.root.after(int(AUTOSTART_RETRY_SEC * 1000), self.auto_start_if_ready)

    # after() ラッパ
    def after(self, ms, fn):
        try:
            self.root.after(ms, fn)
        except Exception:
            pass

    # ログ
    def log(self, msg):
        ts = datetime.datetime.now().strftime("%H:%M:%S")
        line = "[%s] %s\n" % (ts, msg)
        def _append():
            self.log_box.configure(state="normal")
            self.log_box.insert("end", line)
            self.log_box.see("end")
            self.log_box.configure(state="disabled")
        self.after(0, _append)

    # スタートアップ
    def toggle_startup(self):
        want = self.var_startup.get()
        try:
            set_startup(want)
            self.log("Windowsスタートアップ登録: %s" % ("ON" if want else "OFF"))
        except OSError as e:
            self.log("スタートアップ設定に失敗: %s" % e)
            self.var_startup.set(startup_enabled())

    # 更新履歴
    def show_changelog(self):
        self._changelog_window(read_changelog(), "更新履歴")

    def maybe_show_changelog_on_update(self):
        last = self.cfg.get("last_seen_version", "")
        if last != APP_VERSION:
            if last:
                text, title = read_changelog(), "更新されました (v%s)" % APP_VERSION
                if self.is_hidden():
                    # 非表示起動中に更新履歴だけが画面に出ないよう、表示されるまで保留
                    self._pending_changelog = (text, title)
                else:
                    self._changelog_window(text, title)
            self.cfg["last_seen_version"] = APP_VERSION
            # 記録できないと、次の手動起動も「更新直後」と判定して隠してしまう（main で使う）
            self._seen_version_saved = self.persist()

    def _changelog_window(self, text, title):
        win = tk.Toplevel(self.root)
        win.title(title)
        win.geometry("560x460")
        box = scrolledtext.ScrolledText(win, wrap="word")
        box.pack(fill="both", expand=True, padx=8, pady=8)
        box.insert("1.0", text)
        box.configure(state="disabled")
        ttk.Button(win, text="閉じる", command=win.destroy).pack(pady=6)

    # フォルダ操作
    def pick_watch(self):
        d = filedialog.askdirectory(title="監視元フォルダを選択", initialdir=self.var_watch.get() or "D:/")
        if d:
            self.var_watch.set(os.path.normpath(d))
            self.persist()

    def pick_out(self):
        d = filedialog.askdirectory(title="出力先フォルダを選択", initialdir=self.var_out.get() or "D:/")
        if d:
            self.var_out.set(os.path.normpath(d))
            self.persist()

    def open_folder(self, path):
        if path and os.path.isdir(path):
            try:
                os.startfile(path)
            except Exception as e:
                self.log("フォルダを開けません: %s" % e)
        else:
            messagebox.showwarning("フォルダ", "有効なフォルダが指定されていません。")

    def persist(self):
        """設定と処理済み記録を保存する。画面（×・フォルダ選択）と監視スレッドの両方から
        呼ばれるので、ロックで直列化する（同時書き込みや走査中の set 変更で
        config.json＝フォルダ設定と処理済み記録を壊さないため）。"""
        # 画面の入力値は画面（主スレッド）から呼ばれた時だけ読む。監視スレッドからは
        # 最後に保存したフォルダ設定のまま処理済み記録だけを書く（Tk を別スレッドから
        # 触らない。終了処理中など mainloop が回っていない時に例外で保存が抜けるため）
        on_main = threading.current_thread() is threading.main_thread()
        watch = self.var_watch.get() if on_main else None
        out = self.var_out.get() if on_main else None
        with self._persist_lock:
            if on_main:
                self.cfg["watch_folder"] = watch
                self.cfg["output_folder"] = out
            self.cfg["processed"] = sorted(self.processed)
            ok = save_config(self.cfg)
        if not ok:
            # 元の config.json は無傷。処理済み記録はメモリに残り、次回の保存で書かれる
            self.log("⚠ 設定の保存に失敗しました（次回の保存で再試行します）。")
        return ok

    # 処理 (ファイル名で処理済み判定 → 再起動・監視再開後も再処理しない)
    def process_file(self, path):
        out_dir = self.var_out.get()
        if not out_dir or not os.path.isdir(out_dir):
            self.log("⚠ 出力先フォルダが未設定です。")
            return False
        name = os.path.basename(path)
        try:
            data = parse_txt(path)
        except Exception as e:
            self.log("✖ 解析失敗 %s : %s" % (name, e))
            return False
        out_path = os.path.join(out_dir, os.path.splitext(name)[0] + ".csv")
        try:
            write_csv(data, out_path)
        except Exception as e:
            self.log("✖ CSV出力失敗 %s : %s" % (name, e))
            return False
        self.log("✔ %s → %s (%s %s %s)" % (
            name, os.path.basename(out_path),
            data["患者番号"], data["漢字氏名"], data["最終来局日"]))
        return True

    def scan_once(self, force=False):
        # 処理中は自動更新の適用を待たせる（監視スレッドと［今すぐ全処理］も直列にする）
        with self._scan_lock:
            self._scan_once(force)

    def _scan_once(self, force=False):
        wdir = self.var_watch.get()
        if not wdir or not os.path.isdir(wdir):
            if force:
                self.log("⚠ 監視元フォルダが未設定です。")
            return
        try:
            files = [f for f in os.listdir(wdir) if f.lower().endswith(".txt")]
        except Exception as e:
            self.log("フォルダ読み取りエラー: %s" % e)
            return
        # 未処理(ファイル名ベース)のみ抽出
        todo = [f for f in sorted(files) if f not in self.processed]
        if not todo:
            if force:
                self.log("新規に処理するTXTはありませんでした。")
            return
        if len(todo) > 5:
            self.log("未処理 %d 件を処理します…" % len(todo))
        done = 0
        for f in todo:
            if self.process_file(os.path.join(wdir, f)):
                with self._persist_lock:
                    self.processed.add(f)
                done += 1
            else:
                # 失敗した場合も再試行を避けるなら add するが、
                # ここでは成功したものだけ記録し、失敗は次回再試行する
                pass
        if done:
            self.persist()
            self.log("%d 件を処理しました。" % done)

    def process_all_now(self):
        threading.Thread(target=lambda: self.scan_once(force=True), daemon=True).start()

    def clear_processed(self):
        if messagebox.askyesno("確認", "処理済み履歴をクリアします。\n次回スキャン時に全TXTが再処理されます。よろしいですか？"):
            with self._persist_lock:
                self.processed.clear()
            self.persist()
            self.log("処理済み履歴をクリアしました。")

    # 監視スレッド
    def toggle_monitor(self):
        if self.monitoring:
            self.stop_monitor()
        else:
            self.start_monitor()

    def start_monitor(self):
        if self.monitoring:
            return
        if not self.var_watch.get() or not os.path.isdir(self.var_watch.get()):
            messagebox.showwarning("監視", "有効な監視元フォルダを指定してください。")
            return
        if not self.var_out.get() or not os.path.isdir(self.var_out.get()):
            messagebox.showwarning("監視", "有効な出力先フォルダを指定してください。")
            return
        self.persist()
        self.monitoring = True
        self._stop_evt.clear()
        threading.Thread(target=self._monitor_loop, daemon=True).start()
        self.btn_toggle.configure(text="監視停止")
        self.lbl_status.configure(text="監視中", foreground="#080")
        self.log("監視を開始しました（%.0f秒間隔）: %s" % (POLL_INTERVAL, self.var_watch.get()))

    def stop_monitor(self):
        self.monitoring = False
        self._stop_evt.set()
        self.btn_toggle.configure(text="監視開始")
        self.lbl_status.configure(text="停止中", foreground="#a00")
        self.log("監視を停止しました。")

    def _monitor_loop(self):
        while not self._stop_evt.is_set():
            try:
                self.scan_once(force=False)
            except Exception:
                self.log("監視エラー:\n" + traceback.format_exc())
            self._stop_evt.wait(POLL_INTERVAL)

    # 終了
    def on_close(self):
        """×ボタン: 監視は続けたままウィンドウを隠す（完全終了は［終了］ボタン）。"""
        self.persist()
        self.root.withdraw()
        if self.monitoring:
            self.log("ウィンドウを閉じました。監視は続いています。")

    def quit_app(self):
        if self._quitting:
            return
        self._quitting = True
        # 途中で例外が出ても必ずウィンドウ破棄まで進める（止まると監視停止済みのまま
        # 多重起動防止を握り続け、更新後の新版が起動できなくなるため）
        try:
            if self.monitoring:
                self.stop_monitor()
        except Exception:
            pass
        try:
            self.persist()
        except Exception:
            pass
        try:
            self.root.destroy()
        except Exception:
            pass


# この版より前は、スタートアップ登録も更新後の再起動も「引数なし」だった
# （v1.2.0 から登録は --autostart、v1.2.1 から更新後の再起動に引数を付ける）
LEGACY_PLAIN_LAUNCH_BEFORE = "1.2.0"


def start_hidden(autostart, relaunch, last_seen_version):
    """(ウィンドウを出さずに起動するか, 更新直後の初回起動か)。
    ・--autostart: 非表示（従来どおり）
    ・--relaunch（v1.2.0 以降の更新後）: 旧版が付けた --autostart に従う
      （画面を開いて更新したなら表示のまま）
    ・引数なし: v1.1.0 以前からの更新直後の初回起動なら非表示。設定の last_seen_version
      （v1.0.0 から起動のたびに記録）が今の版と違えば更新直後。
      v1.1.0 以前は PC 起動時の登録も引数なしなので、更新後最初の PC 起動で画面が出ていた。
      v1.2.0 からの更新で引数なしの起動は手動（v1.2.0 の登録は --autostart 付き、かつ
      v1.2.0 の更新処理は新版を起動しない）なので表示する。記録が無い（新規）も表示。"""
    after_update = update_launch.launched_after_update(
        last_seen_version, APP_VERSION, has_settings=False)
    legacy = bool(after_update and compare_versions(
        (last_seen_version or "").strip(), LEGACY_PLAIN_LAUNCH_BEFORE) < 0)
    return bool(autostart or (legacy and not relaunch)), after_update


def main():
    autostart = AUTOSTART_ARG in sys.argv[1:]
    relaunch = False
    taken_over = 0
    if instance_guard is not None:
        relaunch, old_target = instance_guard.parse_relaunch(sys.argv[1:])
        if relaunch:
            # 自動更新後: 旧版の終了を待ち、終了し損ねていれば bat が指定した旧プロセス
            # （PID と作成時刻が一致するもの）だけ止めて引き継ぐ。利用者が起動した正常な
            # インスタンスは止めない。引き継げなければ画面で知らせる（黙って終了しない）
            ok, taken_over = instance_guard.acquire_for_relaunch(
                MUTEX_NAME, RELAUNCH_WAIT_SEC, target=old_target, title="NSIPS 転記ツール")
            if not ok:
                return
        elif not instance_guard.acquire(MUTEX_NAME):
            # 既に起動している。スタートアップの重複は何もせず終了し、
            # 手動（ランチャー含む）の 2 つ目は動いている方の画面を出す。
            if not autostart and not instance_guard.show_existing():
                instance_guard.message(
                    "NSIPS 転記ツール",
                    "NSIPS 転記ツールは既に起動しています。\n"
                    "アプリランチャーのパネルをクリックすると画面を表示できます。")
            return
    # 更新直後の初回起動は、引数なし（旧版の更新処理）でもウィンドウを出さない
    hidden, after_update = start_hidden(
        autostart, relaunch, load_config().get("last_seen_version", ""))
    root = tk.Tk()
    if hidden:
        root.withdraw()     # スタートアップ起動: ウィンドウを出さずに監視だけ始める
    app = App(root, autostart=hidden)
    if after_update and hidden and not autostart:
        if app._seen_version_saved:
            app.log("更新後の起動のため、画面を出さずに起動しました（v%s）" % APP_VERSION)
        else:
            # 今回の版を記録できない → 次の手動起動も隠してしまうので、今回は表示する
            app.show_window()
    if taken_over:
        app.log("更新前のプロセスが終了しなかったため停止して引き継ぎました（%d 件）" % taken_over)
    root.mainloop()
    if instance_guard is not None:
        # 残ったスレッド等でプロセスが終わらず多重起動防止を握り続けるのを防ぐ
        instance_guard.exit_watchdog()


if __name__ == "__main__":
    main()
