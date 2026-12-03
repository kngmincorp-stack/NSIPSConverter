# -*- coding: utf-8 -*-
"""自動更新を画面に出さずに行うための共通部品。

1. 更新直後の起動を見分ける（ウィンドウを出さずに起動するため）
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

2. 自動更新のやり直しループの歯止め（update_attempt.json）
   置き換えに失敗した・タグと中身の版がずれている等で、無表示のまま
   「再起動→再ダウンロード→即適用→終了」を繰り返さないよう、適用する直前に
   「適用を試みた版・回数・時刻」を記録する。同じ版を MAX_AUTO_ATTEMPTS 回試しても
   今の版が上がっていなければ、その版の自動適用をやめ、1 度だけ画面で知らせる。
   今の版が目標以上になったら記録を消す。手動の［更新を確認］は止めない。

3. 更新用 bat の共通部品（PyInstaller の環境変数を消す、Windows のコマンドはフルパス）

このファイルは NSIPS / Cloud Printer / Gmail PNG Converter / FAX Print Receiver で
同一内容に保つ（tests/test_update_launch.py も同一）。
"""
import json
import os
import shutil
import tempfile
import time

MARKER_NAME = "last_run_version.txt"
ATTEMPT_NAME = "update_attempt.json"
MAX_AUTO_ATTEMPTS = 2
# ダウンロード済みで適用を待っている新版を使ってよい時間。過ぎたら捨てて取り直す
PREPARED_MAX_AGE_SEC = 24 * 3600
# 起動時に消す「前のプロセスが残した更新用一時フォルダ」の古さ（実行中の bat と競合しない余裕）
STALE_TMP_AGE_SEC = 10 * 60

# 読めなかったことを表す値（「記録なし」とは区別する）
UNREADABLE = object()


# ---------------------------------------------------------------------------
# 版の比較
# ---------------------------------------------------------------------------
def version_tuple(v):
    parts = []
    for p in str(v or "").strip().lstrip("vV").split("."):
        num = "".join(ch for ch in p if ch.isdigit())
        parts.append(int(num) if num else 0)
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts)


def is_newer(a, b):
    """a が b より新しいか。"""
    return version_tuple(a) > version_tuple(b)


# ---------------------------------------------------------------------------
# 1. 更新直後の起動
# ---------------------------------------------------------------------------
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


def _atomic_write(path, text):
    """一時ファイル→置き換え（途中で落ちても壊れた記録を残さない）。"""
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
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


def write_marker(path, version):
    """今回の版を記録する。"""
    return _atomic_write(path, version)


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


# ---------------------------------------------------------------------------
# 2. やり直しループの歯止め
# ---------------------------------------------------------------------------
def load_attempt(path):
    """記録（dict）。無い・壊れている場合は None。"""
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            rec = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(rec, dict) or not isinstance(rec.get("target"), str):
        return None
    try:
        rec["count"] = int(rec.get("count", 0))
    except (TypeError, ValueError):
        rec["count"] = 0
    rec["notified"] = bool(rec.get("notified", False))
    return rec


def record_attempt(path, target, now=None):
    """適用する直前に呼ぶ。同じ版なら回数を 1 増やす。書けたら True。"""
    rec = load_attempt(path)
    if rec and version_tuple(rec["target"]) == version_tuple(target):
        rec["count"] += 1
    else:
        rec = {"target": str(target), "count": 1, "notified": False}
    rec["time"] = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now or time.time()))
    return _atomic_write(path, json.dumps(rec, ensure_ascii=False))


def attempt_writable(path):
    """記録を書けるか（ダウンロードの前に確かめる。書けない所では自動更新しない）。"""
    probe = path + ".probe"
    try:
        with open(probe, "w", encoding="utf-8") as f:
            f.write("x")
        os.remove(probe)
        return True
    except OSError:
        try:
            os.remove(probe)
        except OSError:
            pass
        return False


def clear_attempt(path):
    try:
        os.remove(path)
    except FileNotFoundError:
        pass
    except OSError:
        pass


def check_attempt(path, current_version):
    """起動時に呼ぶ。(自動適用をやめている版 または None, 今回画面で知らせるか)。
    今の版が目標以上なら（更新できた）記録を消す。"""
    rec = load_attempt(path)
    if rec is None:
        return None, False
    if not is_newer(rec["target"], current_version):
        clear_attempt(path)
        return None, False
    if rec["count"] < MAX_AUTO_ATTEMPTS:
        return None, False
    notify = not rec["notified"]
    if notify:
        rec["notified"] = True
        _atomic_write(path, json.dumps(rec, ensure_ascii=False))
    return rec["target"], notify


def auto_allowed(blocked_target, remote_version):
    """自動更新してよいか（止めている版と同じ版なら自動では適用しない。より新しい版は試す）。"""
    if not blocked_target:
        return True
    return version_tuple(remote_version) != version_tuple(blocked_target)


def blocked_message(target):
    return ("⚠ v%s への自動更新が %d 回続けて完了しなかったため、自動更新を止めています。"
            "［更新を確認］から手動で更新してください（直らない場合は配布元に連絡してください）。"
            % (target, MAX_AUTO_ATTEMPTS))


# ---------------------------------------------------------------------------
# 3. 更新用 bat の共通部品・一時フォルダ
# ---------------------------------------------------------------------------
# onefile の exe が子プロセスへ伝える変数。これを持ったまま同じ exe を起動すると、
# 新しい exe が旧プロセスの展開先を使おうとして起動に失敗する
# （PyInstaller 6.x: "Security validation failure" / "Failed to load Python DLL"）
PYI_ENV_VARS = ("_PYI_APPLICATION_HOME_DIR", "_PYI_ARCHIVE_FILE",
                "_PYI_PARENT_PROCESS_LEVEL", "_PYI_SPLASH_IPC", "_MEIPASS2")

SYS32 = r"%SystemRoot%\System32"
TIMEOUT = SYS32 + r"\timeout.exe"       # Git の timeout 等が PATH の先にあっても Windows のものを使う
TASKLIST = SYS32 + r"\tasklist.exe"
TASKKILL = SYS32 + r"\taskkill.exe"
FIND = SYS32 + r"\find.exe"
PING = SYS32 + r"\PING.EXE"
ROBOCOPY = SYS32 + r"\Robocopy.exe"
XCOPY = SYS32 + r"\xcopy.exe"


def bat_env_clear_lines():
    """bat の先頭に置く行（二重防御。Popen にも clean_env() を渡す）。"""
    return ['set "%s="' % k for k in PYI_ENV_VARS]


def clean_env(environ=None):
    env = dict(os.environ if environ is None else environ)
    return {k: v for k, v in env.items()
            if not (k.upper().startswith("_PYI") or k.upper().startswith("_MEI"))}


def cleanup_stale_dirs(prefix, base=None, max_age_sec=STALE_TMP_AGE_SEC, now=None):
    """前のプロセスが残した更新用一時フォルダ（prefix で始まるもの）を消す。消した数。"""
    if not prefix:
        return 0
    base = base or tempfile.gettempdir()
    now = now or time.time()
    n = 0
    try:
        names = os.listdir(base)
    except OSError:
        return 0
    for name in names:
        if not name.startswith(prefix):
            continue
        p = os.path.join(base, name)
        try:
            if not os.path.isdir(p) or os.path.islink(p):
                continue
            if now - os.path.getmtime(p) < max_age_sec:
                continue
        except OSError:
            continue
        shutil.rmtree(p, ignore_errors=True)
        if not os.path.exists(p):
            n += 1
    return n


def verify_download(path, sha256_hex, content_length=None, api_size=None, api_digest=None,
                    require_exe=False, min_size=1):
    """ダウンロードした更新ファイルを検証する。問題があれば ValueError（理由つき）。
    ・Content-Length / GitHub API の size と実サイズが一致する
    ・GitHub API の digest（"sha256:..."）があれば一致する
    ・require_exe: 先頭が MZ（exe）である"""
    size = os.path.getsize(path)
    if size < min_size:
        raise ValueError("更新ファイルが小さすぎます（%d bytes）" % size)
    if content_length is not None and size != int(content_length):
        raise ValueError("ダウンロードが不完全です（%d/%s bytes）" % (size, content_length))
    if isinstance(api_size, int) and api_size > 0 and size != api_size:
        raise ValueError("更新ファイルの大きさが公開情報と違います（%d/%d bytes）" % (size, api_size))
    if isinstance(api_digest, str) and api_digest.lower().startswith("sha256:"):
        if api_digest.split(":", 1)[1].strip().lower() != (sha256_hex or "").lower():
            raise ValueError("更新ファイルのハッシュが公開情報と一致しません")
    if require_exe:
        with open(path, "rb") as f:
            if f.read(2) != b"MZ":
                raise ValueError("更新ファイルが exe ではありません")


def prepared_is_fresh(prepared_at, now=None):
    return (now or time.time()) - prepared_at < PREPARED_MAX_AGE_SEC
