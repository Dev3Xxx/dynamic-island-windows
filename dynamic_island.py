"""
Dynamic Island для Windows 10/11
================================
- плавающая «таблетка» сверху по центру экрана, поверх всех окон
- плеер (Spotify, YouTube в браузере, Яндекс Музыка и т.д.): обложка, волна, прогресс, пауза/следующий/предыдущий
- входящие звонки Discord / Telegram: аватарка, имя, приложение, кнопки «принять / отклонить»
- таймер: оранжевые часики рядом с островом
- индикатор громкости, подключение зарядки
- пружинная анимация как на iPhone

Управление
  ЛКМ по острову — развернуть / свернуть   (сам остров НИКОГДА не раскрывается без клика)
  ПКМ — меню (быстрый таймер, тест звонка, выход)

Запуск:  pythonw dynamic_island.py
Флаги:   --debug       печатать в консоль все уведомления Windows (помогает настроить детектор звонков)
         --demo-call   через 2 секунды показать тестовый звонок
         --install-autostart / --remove-autostart   включить / выключить запуск вместе с Windows
"""
import atexit, sys, os, re, time, math, asyncio, threading, sqlite3, shutil, tempfile, hashlib, ctypes
import urllib.request, urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

from PyQt6.QtCore import QLockFile, Qt, QTimer, QRectF, QPointF, QEvent, pyqtSignal, QObject
from PyQt6.QtGui import (QPainter, QColor, QFont, QFontMetrics, QPixmap, QPainterPath, QImage,
                         QPolygonF, QPen, QTextOption, QBrush, QLinearGradient, QIntValidator)
from PyQt6.QtWidgets import QApplication, QWidget, QMenu, QLineEdit

try:
    import psutil
except ImportError:
    psutil = None

# ======================= НАСТРОЙКИ =======================
TOP_MARGIN = 8          # отступ острова от верха экрана
K, C = 300.0, 24.0      # жёсткость и затухание пружины (меньше C = больше «резинки»)
CALL_TIMEOUT = 40       # через сколько секунд карточка звонка исчезнет сама
RESTORE_FOCUS = True    # после «принять/отклонить» вернуть фокус обратно (например, в игру)
BUBBLE_GAP = 8          # расстояние между островом и часиками таймера
TIMER_PRESETS = (5, 10, 15, 25)   # быстрые кнопки в панели таймера (минуты)

# Приложения для звонков.
#   match  — кусочек имени приложения в уведомлении Windows
#   exes   — процессы, окно которых мы фокусируем, чтобы нажать клавиши
#   accept/decline — горячие клавиши (None = только открыть окно приложения)
CALL_APPS = {
    "discord":  dict(label="Discord",  match=("discord",),  exes=("discord.exe", "discordptb.exe", "discordcanary.exe"),
                     accept=("ctrl", "enter"), decline=("esc",)),
    "telegram": dict(label="Telegram", match=("telegram",), exes=("telegram.exe",),
                     accept=None, decline=None),
}
# Фразы, по которым уведомление считается звонком (регистр не важен)
CALL_PHRASES = ("incoming call", "incoming voice call", "incoming video call", "is calling", "calling you",
                "входящий звонок", "входящий вызов", "входящий видеозвонок", "звонит", "вызывает")
CALL_IGNORE = ("missed", "пропущен")
# ==========================================================

SIZES = {"idle": (124, 34), "compact": (270, 36), "media": (410, 170), "timer": (300, 124),
         "settimer": (320, 128), "call": (392, 72)}
AVATAR_DIR = Path(__file__).resolve().parent / "avatars"
DEBUG = "--debug" in sys.argv

AL = Qt.AlignmentFlag
WHITE = QColor(255, 255, 255)
GRAY = QColor(255, 255, 255, 150)
ORANGE = QColor(255, 159, 10)
GREEN = QColor(48, 209, 88)
RED = QColor(255, 69, 58)
NOPEN = Qt.PenStyle.NoPen

# ---------------- Win32 ----------------
user32 = None
if sys.platform == "win32":
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    try:
        user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
        user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsIconic.argtypes = [wintypes.HWND]
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    except AttributeError:
        pass

VK = {"ctrl": 0x11, "shift": 0x10, "alt": 0x12, "enter": 0x0D, "esc": 0x1B, "tab": 0x09, "space": 0x20}


def set_noactivate(widget, on):
    """WS_EX_NOACTIVATE: клик по окну не забирает фокус у игры/приложения. on=False — нужно для ввода текста."""
    if not user32:
        return
    try:
        hwnd = int(widget.winId())
        st = user32.GetWindowLongPtrW(hwnd, -20)
        st = (st | 0x08000000) if on else (st & ~0x08000000)
        user32.SetWindowLongPtrW(hwnd, -20, st)
    except Exception as e:
        print("noactivate:", e)


def send_keys(keys):
    vks = [VK.get(k) or ord(k.upper()) for k in keys]
    for v in vks:
        user32.keybd_event(v, 0, 0, 0)
    for v in reversed(vks):
        user32.keybd_event(v, 0, 2, 0)


def find_app_windows(exes):
    """Видимые окна процессов из exes, самые большие первыми."""
    if not user32 or not psutil:
        return []
    found = []
    enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, _):
        try:
            if user32.GetWindowTextLengthW(hwnd) == 0 or not user32.IsWindowVisible(hwnd):
                return True
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if psutil.Process(pid.value).name().lower() in exes:
                r = wintypes.RECT()
                user32.GetWindowRect(hwnd, ctypes.byref(r))
                found.append(((r.right - r.left) * (r.bottom - r.top), hwnd))
        except Exception:
            pass
        return True
    user32.EnumWindows(enum_proc(cb), 0)
    return [h for _, h in sorted(found, reverse=True)]


def focus_window(hwnd):
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)                          # SW_RESTORE
    user32.keybd_event(VK["alt"], 0, 0, 0)                  # трюк: снимает блокировку SetForegroundWindow
    user32.keybd_event(VK["alt"], 0, 2, 0)
    user32.SetForegroundWindow(hwnd)


def do_call_action(app_key, action):
    """Принять/отклонить звонок: фокусируем окно приложения и жмём его горячие клавиши."""
    cfg = CALL_APPS.get(app_key)
    if not cfg or not user32:
        print("call action: доступно только на Windows")
        return False
    wins = find_app_windows(cfg["exes"])
    if not wins:
        print(f"call action: окно {cfg['label']} не найдено (оно свёрнуто в трей?)")
        return False
    hwnd, prev, keys = wins[0], user32.GetForegroundWindow(), cfg.get(action)
    focus_window(hwnd)

    def send():
        if keys:
            send_keys(keys)
            if RESTORE_FOCUS and prev and prev != hwnd:
                QTimer.singleShot(350, lambda: user32.SetForegroundWindow(prev))
    QTimer.singleShot(220, send)
    return True


# ---------------- автозапуск (реестр текущего пользователя, без прав админа) ----------------
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "DynamicIslandPC"


def autostart_enabled():
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, RUN_NAME)
        return True
    except (ImportError, OSError):
        return False


def set_autostart(on):
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            if on:
                pyw = Path(sys.executable).with_name("pythonw.exe")
                winreg.SetValueEx(k, RUN_NAME, 0, winreg.REG_SZ, f'"{pyw}" "{Path(__file__).resolve()}"')
            elif autostart_enabled():
                winreg.DeleteValue(k, RUN_NAME)
    except (ImportError, OSError) as e:
        print("автозапуск:", e)


# ---------------- утилиты рисования ----------------
def fmt(s):
    s = max(0, int(s))
    h, r = divmod(s, 3600)
    m, s = divmod(r, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def poly(p, pts):
    p.drawPolygon(QPolygonF([QPointF(x, y) for x, y in pts]))


def put_text(p, rect, s, px, color, bold=False, align=AL.AlignLeft | AL.AlignVCenter):
    f = QFont("Segoe UI")
    f.setPixelSize(px)
    f.setWeight(QFont.Weight.DemiBold if bold else QFont.Weight.Normal)
    p.setFont(f)
    p.setPen(color)
    s = QFontMetrics(f).elidedText(s, Qt.TextElideMode.ElideRight, int(rect.width()))
    p.drawText(rect, s, QTextOption(align))


def round_pen(col, w=2):
    return QPen(col, w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)


def dist(a, b):
    return math.hypot(a.x() - b.x(), a.y() - b.y())


# ---------------- иконки ----------------
def icon_play(p, cx, cy, s):
    p.setPen(round_pen(WHITE)); p.setBrush(WHITE)
    poly(p, [(cx - s * .35, cy - s * .5), (cx - s * .35, cy + s * .5), (cx + s * .5, cy)])


def icon_pause(p, cx, cy, s):
    p.setPen(NOPEN); p.setBrush(WHITE)
    for dx in (-s * .38, s * .1):
        p.drawRoundedRect(QRectF(cx + dx, cy - s * .5, s * .28, s), 2, 2)


def icon_skip(p, cx, cy, s, d):
    p.setPen(round_pen(WHITE)); p.setBrush(WHITE)
    for off in (-s * .5, 0):
        x0 = cx + d * off
        poly(p, [(x0, cy - s * .4), (x0, cy + s * .4), (x0 + d * s * .5, cy)])


def icon_bolt(p, cx, cy, col):
    p.setPen(NOPEN); p.setBrush(col)
    poly(p, [(cx + 2, cy - 10), (cx - 6, cy + 2), (cx - 1, cy + 2), (cx - 3, cy + 10), (cx + 6, cy - 3), (cx + 1, cy - 3)])


def icon_timer(p, cx, cy, col):
    p.setBrush(Qt.BrushStyle.NoBrush); p.setPen(round_pen(col))
    p.drawEllipse(QPointF(cx, cy), 8, 8)
    p.drawLine(QPointF(cx, cy), QPointF(cx, cy - 5))
    p.drawLine(QPointF(cx, cy), QPointF(cx + 3.5, cy + 2))


def icon_speaker(p, cx, cy, vol, muted):
    p.setPen(NOPEN); p.setBrush(WHITE)
    poly(p, [(cx - 10, cy - 3.5), (cx - 5, cy - 3.5), (cx + 1, cy - 8), (cx + 1, cy + 8), (cx - 5, cy + 3.5), (cx - 10, cy + 3.5)])
    p.setBrush(Qt.BrushStyle.NoBrush); p.setPen(round_pen(WHITE))
    if muted or vol <= 0.001:
        p.drawLine(QPointF(cx + 5, cy - 4), QPointF(cx + 12, cy + 4))
        p.drawLine(QPointF(cx + 12, cy - 4), QPointF(cx + 5, cy + 4))
    else:
        for i in range(1 + (vol > .33) + (vol > .66)):
            r = 5 + i * 4
            p.drawArc(QRectF(cx + 1 - r, cy - r, 2 * r, 2 * r), -45 * 16, 90 * 16)


def icon_check(p, c, col=WHITE):
    p.setBrush(Qt.BrushStyle.NoBrush); p.setPen(round_pen(col, 3))
    p.drawPolyline(QPolygonF([QPointF(c.x() - 7, c.y()), QPointF(c.x() - 2, c.y() + 6), QPointF(c.x() + 8, c.y() - 6)]))


def draw_wave(p, right, cy, color, playing, t):
    p.setPen(NOPEN); p.setBrush(color)
    n = 5
    x = right - n * 5 + 2
    for i in range(n):
        a = 0.5 + 0.5 * math.sin(t * 6 + i * 1.9) * math.sin(t * 2.3 + i) if playing else 0.0
        hh = 4 + a * 14
        p.drawRoundedRect(QRectF(x + i * 5, cy - hh / 2, 3, hh), 1.5, 1.5)


def blit_cover(p, rect, pix):
    s = pix.scaled(int(rect.width()), int(rect.height()),
                   Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation)
    p.drawPixmap(int(rect.x() - (s.width() - rect.width()) / 2), int(rect.y() - (s.height() - rect.height()) / 2), s)


def draw_cover(p, rect, pix, radius):
    path = QPainterPath()
    path.addRoundedRect(rect, radius, radius)
    p.save()
    p.setClipPath(path, Qt.ClipOperation.IntersectClip)
    if pix and not pix.isNull():
        blit_cover(p, rect, pix)
    else:
        p.fillRect(rect, QColor(58, 58, 62))
        put_text(p, rect, "♪", int(rect.height() * .5), GRAY, False, AL.AlignCenter)
    p.restore()


def initials(name):
    parts = [w for w in re.split(r"[\s_.\-]+", name) if w]
    return "".join(w[0] for w in parts[:2]).upper() or "?"


def draw_avatar(p, rect, pix, name):
    """Круглая аватарка; если картинки нет — цветной кружок с инициалами, как у контактов на iPhone."""
    path = QPainterPath()
    path.addEllipse(rect)
    p.save()
    p.setClipPath(path, Qt.ClipOperation.IntersectClip)
    if pix and not pix.isNull():
        blit_cover(p, rect, pix)
    else:
        hue = int(hashlib.md5(name.encode("utf-8")).hexdigest(), 16) % 360
        g = QLinearGradient(rect.topLeft(), rect.bottomRight())
        g.setColorAt(0, QColor.fromHsv(hue, 120, 235))
        g.setColorAt(1, QColor.fromHsv(hue, 190, 160))
        p.fillRect(rect, QBrush(g))
        put_text(p, rect, initials(name), int(rect.height() * .42), WHITE, True, AL.AlignCenter)
    p.restore()


def find_avatar_override(name):
    """avatars/<имя>.png|jpg|webp — своя аватарка для контакта (имя файла = ник, без учёта регистра)."""
    try:
        for f in AVATAR_DIR.iterdir():
            if f.stem.lower() == name.lower() and f.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"):
                return f.read_bytes()
    except Exception:
        pass
    return None


# ---------------- медиа (Windows SMTC) ----------------
class MediaWorker(QObject):
    updated = pyqtSignal(dict)

    def __init__(self):
        super().__init__()
        self.loop = asyncio.new_event_loop()
        self.session = None
        self._key = None
        self._thumb = None
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        asyncio.set_event_loop(self.loop)
        self.loop.create_task(self._poll())
        self.loop.run_forever()

    async def _poll(self):
        try:
            try:
                from winsdk.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as M
            except ImportError:
                from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as M
            mgr = await M.request_async()
        except Exception as e:
            print("Не удалось подключить медиа-API (установи winsdk):", e)
            return
        while True:
            try:
                s = mgr.get_current_session()
                self.session = s
                self.updated.emit({} if s is None else await self._read(s))
            except Exception as e:
                print("media:", e)
            await asyncio.sleep(0.4)

    async def _read(self, s):
        p = await s.try_get_media_properties_async()
        playing = int(s.get_playback_info().playback_status) == 4
        tl = s.get_timeline_properties()
        pos = tl.position.total_seconds()
        dur = (tl.end_time - tl.start_time).total_seconds()
        if playing:
            try:
                pos += (datetime.now(timezone.utc) - tl.last_updated_time).total_seconds()
            except Exception:
                pass
        pos = max(0.0, min(pos, dur)) if dur > 0 else 0.0
        key = (p.title, p.artist)
        if key != self._key:
            self._key = key
            self._thumb = await self._thumbnail(p)
        return dict(title=p.title, artist=p.artist, playing=playing, pos=pos, dur=dur, thumb=self._thumb)

    async def _thumbnail(self, p):
        try:
            if not p.thumbnail:
                return None
            try:
                from winsdk.windows.storage.streams import DataReader
            except ImportError:
                from winrt.windows.storage.streams import DataReader
            st = await p.thumbnail.open_read_async()
            r = DataReader(st)
            await r.load_async(st.size)
            buf = bytearray(st.size)
            r.read_bytes(buf)
            return bytes(buf)
        except Exception:
            return None

    def cmd(self, name, arg=None):
        asyncio.run_coroutine_threadsafe(self._cmd(name, arg), self.loop)

    async def _cmd(self, name, arg):
        s = self.session
        if not s:
            return
        try:
            if name == "toggle":
                await s.try_toggle_play_pause_async()
            elif name == "next":
                await s.try_skip_next_async()
            elif name == "prev":
                await s.try_skip_previous_async()
            elif name == "seek":
                await s.try_change_playback_position_async(int(arg * 10_000_000))
        except Exception as e:
            print("cmd:", e)


# ---------------- звонки Discord / Telegram ----------------
class CallWatcher(QObject):
    """
    Следит за базой тост-уведомлений Windows (wpndatabase.db) и ловит входящие звонки Discord/Telegram.
    Права на «доступ к уведомлениям» не нужны. Из XML уведомления берём: приложение, имя и аватарку.
    """
    incoming = pyqtSignal(dict)

    JUNK = re.compile(r"(incoming\s+(voice\s+|video\s+)?call|is\s+calling(\s+you)?|calling(\s+you)?|"
                      r"входящий\s+(видео)?(звонок|вызов|видеозвонок)|звонит|вызывает|звонок|вызов)", re.I)

    def __init__(self):
        super().__init__()
        self.tmp = Path(tempfile.mkdtemp(prefix="dynisland_"))
        atexit.register(shutil.rmtree, self.tmp, True)
        if sys.platform == "win32":
            threading.Thread(target=self._run, daemon=True).start()

    # --- чтение БД ---
    def _query(self, db, sql, args=()):
        try:   # лучший вариант: читаем «живую» БД в режиме read-only
            con = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=1)
        except sqlite3.Error:
            con = None
        if con is not None:
            try:
                return con.execute(sql, args).fetchall()
            except sqlite3.Error:
                pass
            finally:
                con.close()
        # запасной: копия базы (+wal/shm) во временную папку
        for suf in ("", "-wal", "-shm"):
            src, dst = Path(str(db) + suf), self.tmp / ("n.db" + suf)
            if src.exists():
                shutil.copyfile(src, dst)
            elif dst.exists():
                dst.unlink()
        con = sqlite3.connect(str(self.tmp / "n.db"))
        try:
            return con.execute(sql, args).fetchall()
        finally:
            con.close()

    def _run(self):
        db = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "Windows" / "Notifications" / "wpndatabase.db"
        if not db.exists():
            print("Не найдена база уведомлений Windows — звонки отслеживаться не будут:", db)
            return
        try:
            last_id = (self._query(db, "SELECT MAX(Id) FROM Notification")[0][0]) or 0
        except Exception as e:
            print("Не удалось прочитать базу уведомлений:", e)
            return
        sql = ("SELECT n.Id, n.Payload, h.PrimaryId FROM Notification n "
               "LEFT JOIN NotificationHandler h ON n.HandlerId = h.RecordId WHERE n.Id > ? ORDER BY n.Id")
        while True:
            try:
                for nid, payload, handler in self._query(db, sql, (last_id,)):
                    last_id = max(last_id, nid)
                    self._handle(nid, payload, handler or "")
            except Exception as e:
                print("уведомления:", e)
            time.sleep(0.7)

    # --- разбор уведомления ---
    def _handle(self, nid, payload, handler):
        if isinstance(payload, bytes):
            payload = payload.decode("utf-8", "ignore")
        payload = (payload or "").replace("\x00", "").lstrip("\ufeff").strip()
        try:
            root = ET.fromstring(payload)
        except ET.ParseError:
            return
        texts = [(t.text or "").strip() for t in root.iter("text") if (t.text or "").strip()]
        if DEBUG:
            print(f"[уведомление] app={handler!r} scenario={root.get('scenario')!r} texts={texts}")
        hid = handler.lower()
        app = next((k for k, c in CALL_APPS.items() if any(m in hid for m in c["match"])), None)
        if not app:
            return
        joined = " ".join(texts).lower()
        if any(x in joined for x in CALL_IGNORE):
            return
        is_call = (root.get("scenario") or "").lower() == "incomingcall" or any(ph in joined for ph in CALL_PHRASES)
        if not is_call:
            return
        label = CALL_APPS[app]["label"]
        cands = [c for c in (self.JUNK.sub("", t).strip(" :-—–·•\u200b") for t in texts)
                 if c and c.lower() != label.lower()]
        name = cands[0] if cands else label
        src = None
        for im in root.iter("image"):
            if (im.get("placement") or "").lower() == "applogooverride":
                src = im.get("src")
                break
            src = src or im.get("src")
        d = dict(id=nid, app=app, label=label, name=name, avatar=None)
        self.incoming.emit(d)                       # показываем сразу, без ожидания аватарки
        data = self._load_image(src)
        if data:
            self.incoming.emit(dict(d, avatar=data))

    @staticmethod
    def _load_image(src):
        if not src:
            return None
        try:
            if src.lower().startswith("http"):
                req = urllib.request.Request(src, headers={"User-Agent": "Mozilla/5.0"})
                return urllib.request.urlopen(req, timeout=3).read()
            path = urllib.parse.unquote(src[8:]) if src.lower().startswith("file:///") else src
            return Path(path).read_bytes()
        except Exception:
            return None


# ---------------- часики таймера рядом с островом ----------------
class TimerBubble(QWidget):
    SIZE, D = 48, 34
    clicked = pyqtSignal()

    def __init__(self, island):
        super().__init__()
        self.island = island
        self.s, self.v = 0.0, 0.0           # масштаб и скорость пружины
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.resize(self.SIZE, self.SIZE)

    def showEvent(self, e):
        super().showEvent(e)
        set_noactivate(self, True)

    def place(self, island_right, island_top):
        off = (self.SIZE - self.D) // 2
        self.move(int(island_right + BUBBLE_GAP - off), int(island_top - off))

    def paintEvent(self, e):
        d = self.D * self.s
        if d < 1:
            return
        p = QPainter(self)
        p.setRenderHints(QPainter.RenderHint.Antialiasing)
        c = QPointF(self.SIZE / 2, self.SIZE / 2)
        p.setPen(NOPEN); p.setBrush(QColor(0, 0, 0))
        p.drawEllipse(c, d / 2, d / 2)
        isl = self.island
        left = max(0.0, (isl.timer_end or 0) - time.time())
        frac = left / isl.timer_total if isl.timer_total else 0
        r = d / 2 - 5.5 * self.s
        ring = QRectF(c.x() - r, c.y() - r, 2 * r, 2 * r)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(round_pen(QColor(255, 159, 10, 55), 2.6))
        p.drawEllipse(ring)
        p.setPen(round_pen(ORANGE, 2.6))
        p.drawArc(ring, 90 * 16, int(-frac * 360 * 16))
        # стрелки: минутная крутится раз в минуту, как у настоящих часов
        a = math.radians((left % 60) / 60 * 360 - 90)
        p.setPen(round_pen(ORANGE, 2))
        p.drawLine(c, QPointF(c.x() + math.cos(a) * 5.5 * self.s, c.y() + math.sin(a) * 5.5 * self.s))
        p.drawLine(c, QPointF(c.x(), c.y() - 3.5 * self.s))

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()


class MinutesEdit(QLineEdit):
    escaped = pyqtSignal()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            self.escaped.emit()
            return
        super().keyPressEvent(e)


# ---------------- сам остров ----------------
class Island(QWidget):
    def __init__(self):
        super().__init__()
        # фокус не забираем через WS_EX_NOACTIVATE (см. set_noactivate) — так его можно включать для ввода минут
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setMouseTracking(True)

        self.media = None
        self.media_t = 0.0
        self.last_playing = 0.0
        self.cover = None
        self.thumb_bytes = None
        self.accent = QColor(WHITE)

        self.timer_end = None
        self.timer_total = 0
        self.transient = None
        self.call = None
        self.dismissed_id = None
        self.panel = None               # None | "media" | "timer" | "settimer" — раскрыто ТОЛЬКО по клику
        self.panel_until = 0.0
        self.panel_opened = 0.0
        self.prev_fg = None
        self.hide_idle = False

        self.mode, self.sig, self.alpha = "idle", None, 0.0
        w, h = SIZES["idle"]
        self.cur, self.vel, self.tgt = [float(w), float(h)], [0.0, 0.0], [w, h]
        self.last = time.time()
        self.last_fast = self.last_batt = self.last_raise = self.last_bubble = 0.0
        self.vol = self.mute = self.plugged = None
        self.endpoint, self.endpoint_failed = None, False

        self.edit = MinutesEdit(self)
        self.edit.setValidator(QIntValidator(1, 999, self))
        self.edit.setPlaceholderText("минуты")
        self.edit.setMaxLength(3)
        self.edit.setStyleSheet("QLineEdit{background:transparent;border:none;color:white;"
                                "font:600 20px 'Segoe UI';selection-background-color:#ff9f0a;}")
        self.edit.returnPressed.connect(self.confirm_timer)
        self.edit.escaped.connect(self.close_panel)
        self.edit.textChanged.connect(lambda _: self.update())
        self.edit.hide()

        self.bubble = TimerBubble(self)
        self.bubble.clicked.connect(self.on_bubble_click)

        self.worker = MediaWorker()
        self.worker.updated.connect(self.on_media)
        self.watcher = CallWatcher()
        self.watcher.incoming.connect(self.on_call)
        self.apply_geometry()
        self.clock = QTimer(self)
        self.clock.timeout.connect(self.tick)
        self.clock.start(16)

    def showEvent(self, e):
        super().showEvent(e)
        set_noactivate(self, self.panel != "settimer")

    # ----- геометрия -----
    def apply_geometry(self):
        scr = QApplication.primaryScreen().geometry()
        w, h = int(round(self.cur[0])), int(round(self.cur[1]))
        self.setGeometry(scr.center().x() - w // 2, scr.top() + TOP_MARGIN, w, h)
        self.bubble.place(self.x() + w, self.y())
        L = self.settimer_layout(w, h)["field"]
        self.edit.setGeometry(int(L.x() + 14), int(L.y()), int(L.width() - 70), int(L.height()))

    # ----- состояние -----
    @property
    def media_active(self):
        return bool(self.media) and (self.media["playing"] or time.time() - self.last_playing < 45)

    def panel_valid(self):
        return {"media": self.media_active, "timer": bool(self.timer_end), "settimer": True}.get(self.panel, False)

    def compute(self, now):
        if self.call:
            return "call"
        if self.panel and now < self.panel_until and self.panel_valid():
            return self.panel
        if self.transient and now < self.transient["until"]:
            return "compact"
        return "compact" if self.media_active else "idle"

    def flash(self, d, secs):
        d["until"] = time.time() + secs
        self.transient = d

    # ----- панели (раскрытие только по клику) -----
    def set_panel(self, name):
        prev = self.panel
        self.panel, self.panel_until, self.panel_opened = name, float("inf"), time.time()
        if name == "settimer" and prev != "settimer":
            self.prev_fg = user32.GetForegroundWindow() if user32 else None
            set_noactivate(self, False)
            self.activateWindow()
        elif prev == "settimer" and name != "settimer":
            self.release_focus()

    def release_focus(self):
        self.edit.hide(); self.edit.clear(); self.edit.clearFocus()
        was_active = self.isActiveWindow()
        set_noactivate(self, True)
        if was_active and self.prev_fg and user32:
            user32.SetForegroundWindow(self.prev_fg)
        self.prev_fg = None

    def close_panel(self):
        was = self.panel
        self.panel, self.panel_until = None, 0.0
        if was == "settimer":
            self.release_focus()

    def open_default_panel(self):
        if self.media_active:
            self.set_panel("media")
        elif self.timer_end:
            self.set_panel("timer")
        else:
            self.set_panel("settimer")

    def on_bubble_click(self):
        if self.call:
            return
        self.set_panel("timer")

    # ----- таймер -----
    def start_timer(self, minutes):
        self.timer_total = minutes * 60
        self.timer_end = time.time() + self.timer_total

    def edit_minutes(self):
        try:
            return int(self.edit.text() or 0)
        except ValueError:
            return 0

    def confirm_timer(self):
        m = self.edit_minutes()
        if m > 0:
            self.start_timer(m)
            self.close_panel()

    def finish_timer(self, now):
        self.timer_end = None
        if self.panel == "timer":
            self.close_panel()
        self.flash({"kind": "timerdone"}, 6)
        try:
            import winsound
            winsound.MessageBeep(winsound.MB_ICONASTERISK)
        except Exception:
            pass

    # ----- звонки -----
    def on_call(self, d):
        if d.get("id") is not None and d["id"] == self.dismissed_id:
            return
        now = time.time()
        pix = None
        raw = find_avatar_override(d["name"]) or d.get("avatar")
        if raw:
            pm = QPixmap()
            if pm.loadFromData(raw):
                pix = pm
        c = self.call
        if c and c["app"] == d["app"] and c["name"] == d["name"]:      # то же уведомление, но с аватаркой / повтор
            c["until"] = now + CALL_TIMEOUT
            if pix:
                c["pix"] = pix
            return
        self.close_panel()
        self.call = dict(id=d.get("id"), app=d["app"], label=d["label"], name=d["name"], pix=pix, t0=now, until=now + CALL_TIMEOUT)
        self.raise_()

    def answer_call(self, accept):
        c, self.call = self.call, None
        if c:
            self.dismissed_id = c["id"]
            do_call_action(c["app"], "accept" if accept else "decline")

    # ----- медиа -----
    def on_media(self, d):
        if not d or not d.get("title"):
            self.media = None
            return
        if d["thumb"] != self.thumb_bytes:
            self.thumb_bytes = d["thumb"]
            self.cover = None
            if d["thumb"]:
                pm = QPixmap()
                if pm.loadFromData(d["thumb"]):
                    self.cover = pm
                    c = QImage.fromData(d["thumb"]).scaled(1, 1, Qt.AspectRatioMode.IgnoreAspectRatio,
                                                           Qt.TransformationMode.SmoothTransformation).pixelColor(0, 0)
                    h, s, v, _ = c.getHsv()
                    self.accent = QColor(235, 235, 245) if (s < 40 or h < 0) else QColor.fromHsv(h, min(255, s + 40), 255)
            if not self.cover:
                self.accent = QColor(WHITE)
        self.media, self.media_t = d, time.time()      # смена трека больше НЕ раскрывает остров
        if d["playing"]:
            self.last_playing = time.time()

    def cur_pos(self):
        m = self.media
        if not m:
            return 0.0
        pos = m["pos"] + ((time.time() - self.media_t) if m["playing"] else 0)
        return min(pos, m["dur"]) if m["dur"] > 0 else pos

    # ----- системные события -----
    def get_endpoint(self):
        try:
            from ctypes import cast, POINTER
            from comtypes import CLSCTX_ALL
            from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
            spk = AudioUtilities.GetSpeakers()
            if hasattr(spk, "EndpointVolume"):
                return spk.EndpointVolume
            return cast(spk.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None), POINTER(IAudioEndpointVolume))
        except Exception as e:
            print("pycaw (громкость отключена):", e)
            return None

    def poll_system(self, now):
        if now - self.last_batt > 2 and psutil:
            self.last_batt = now
            try:
                b = psutil.sensors_battery()
                if b:
                    if self.plugged is False and b.power_plugged:
                        self.flash({"kind": "charge", "pct": int(b.percent)}, 3.5)
                    self.plugged = b.power_plugged
            except Exception:
                pass
        if self.endpoint is None and not self.endpoint_failed:
            self.endpoint = self.get_endpoint()
            self.endpoint_failed = self.endpoint is None
        if self.endpoint is not None:
            try:
                v = round(self.endpoint.GetMasterVolumeLevelScalar(), 2)
                m = bool(self.endpoint.GetMute())
                if self.vol is not None and (v != self.vol or m != self.mute):
                    self.flash({"kind": "volume", "vol": v, "mute": m}, 1.6)
                self.vol, self.mute = v, m
            except Exception:
                self.endpoint = None
        if now - self.last_raise > 3 and self.isVisible() and not QApplication.activePopupWidget():
            self.last_raise = now
            self.raise_()
            if self.bubble.isVisible():
                self.bubble.raise_()

    # ----- главный цикл -----
    def tick(self):
        now = time.time()
        dt = min(now - self.last, 0.05)
        self.last = now
        if now - self.last_fast > 0.15:
            self.last_fast = now
            self.poll_system(now)
        if self.timer_end and now >= self.timer_end:
            self.finish_timer(now)
        if self.call and now >= self.call["until"]:
            self.call = None
        if self.panel == "settimer" and self.edit.hasFocus():
            self.panel_until = float("inf")                      # пока печатаешь — не закрываем
        if self.panel and (now >= self.panel_until or not self.panel_valid()):
            self.close_panel()

        mode = self.compute(now)
        t = self.transient if (mode == "compact" and self.transient and now < self.transient["until"]) else None
        sig = (mode, t["kind"] if t else None)
        if sig != self.sig:
            self.sig, self.mode, self.alpha = sig, mode, 0.0
            self.tgt = list(SIZES[mode])
        self.alpha = min(1.0, self.alpha + dt * 5)

        moving = False
        for i in (0, 1):
            err = self.tgt[i] - self.cur[i]
            if abs(err) > 0.3 or abs(self.vel[i]) > 2:
                self.vel[i] += (K * err - C * self.vel[i]) * dt
                self.cur[i] += self.vel[i] * dt
                moving = True
            else:
                self.cur[i], self.vel[i] = float(self.tgt[i]), 0.0

        # поле ввода показываем, когда панель уже почти раскрылась
        want_edit = (self.mode == "settimer" and self.panel == "settimer" and abs(self.cur[0] - self.tgt[0]) < 8)
        if want_edit and not self.edit.isVisible():
            self.edit.show(); self.edit.setFocus()
        elif not want_edit and self.edit.isVisible():
            self.edit.hide()

        # часики таймера: пружинное появление / исчезновение
        b = self.bubble
        goal = 1.0 if self.timer_end else 0.0
        if abs(goal - b.s) > 0.002 or abs(b.v) > 0.02:
            b.v += (K * (goal - b.s) - C * b.v) * dt
            b.s = max(0.0, b.s + b.v * dt)
            moving = True
        else:
            b.s, b.v = goal, 0.0
        if moving:
            self.apply_geometry()
        if b.s > 0.01 and not b.isVisible():
            self.apply_geometry(); b.show()
        elif b.s <= 0.01 and goal == 0 and b.isVisible():
            b.hide()
        if b.isVisible() and (moving or now - self.last_bubble > 0.1):
            self.last_bubble = now
            b.update()

        if mode == "idle" and self.hide_idle and not moving:
            if self.isVisible():
                self.hide()
        elif not self.isVisible():
            self.show()
        if moving or mode != "idle":
            self.update()

    # ----- рисование -----
    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing |
                         QPainter.RenderHint.SmoothPixmapTransform)
        w, h = self.width(), self.height()
        r = min(h / 2, 34)
        path = QPainterPath()
        path.addRoundedRect(QRectF(0.5, 0.5, w - 1, h - 1), r, r)
        p.fillPath(path, QColor(0, 0, 0))
        p.save()
        p.setClipPath(path)
        p.setOpacity(self.alpha)
        getattr(self, "paint_" + self.mode, lambda *a: None)(p, w, h)
        p.restore()
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(255, 255, 255, 22), 1))
        p.drawPath(path)

    def paint_idle(self, p, w, h):
        pass

    def paint_compact(self, p, w, h):
        cy, now, t = h / 2, time.time(), self.transient
        right = AL.AlignRight | AL.AlignVCenter
        if t and now < t["until"]:
            k = t["kind"]
            if k == "charge":
                icon_bolt(p, 26, cy, GREEN)
                put_text(p, QRectF(46, 0, 120, h), "Заряжается", 13, GRAY)
                put_text(p, QRectF(w - 90, 0, 72, h), f"{t['pct']}%", 14, GREEN, True, right)
            elif k == "volume":
                icon_speaker(p, 28, cy, t["vol"], t["mute"])
                bar = QRectF(52, cy - 3, w - 74, 6)
                p.setPen(NOPEN); p.setBrush(QColor(255, 255, 255, 60)); p.drawRoundedRect(bar, 3, 3)
                v = 0 if t["mute"] else t["vol"]
                p.setBrush(WHITE); p.drawRoundedRect(QRectF(bar.x(), bar.y(), bar.width() * v, 6), 3, 3)
            elif k == "timerdone":
                icon_timer(p, 26, cy, ORANGE)
                put_text(p, QRectF(46, 0, w - 64, h), "Время вышло", 14, ORANGE, True, right)
            return
        if self.media_active:
            draw_cover(p, QRectF(6, 5, h - 10, h - 10), self.cover, 7)
            draw_wave(p, w - 18, cy, self.accent, self.media["playing"], now)

    # --- звонок ---
    @staticmethod
    def call_layout(w, h):
        return dict(avatar=QRectF(14, 12, 48, 48), accept=QPointF(w - 38, h / 2), decline=QPointF(w - 92, h / 2))

    def paint_call(self, p, w, h):
        c = self.call
        if not c:
            return
        L = self.call_layout(w, h)
        now = time.time()
        # пульсирующее кольцо вокруг аватарки
        ph = (now * 1.1) % 1
        a = L["avatar"]
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(48, 209, 88, int((1 - ph) * 150)), 2))
        p.drawEllipse(a.center(), 24 + ph * 8, 24 + ph * 8)
        draw_avatar(p, a, c["pix"], c["name"])
        tw = L["decline"].x() - 22 - 8 - 76
        put_text(p, QRectF(76, 11, tw, 20), c["label"], 12, GRAY)                    # 1 — приложение
        put_text(p, QRectF(76, 31, tw, 28), c["name"], 18, WHITE, True)              # 2 — имя
        for key, col, letter in (("decline", RED, "L"), ("accept", GREEN, "W")):
            pt = L[key]
            p.setPen(NOPEN); p.setBrush(col)
            p.drawEllipse(pt, 22, 22)
            put_text(p, QRectF(pt.x() - 22, pt.y() - 22, 44, 44), letter, 22, WHITE, True, AL.AlignCenter)

    # --- плеер ---
    @staticmethod
    def media_layout(w):
        return dict(cover=QRectF(18, 18, 64, 64), bar=QRectF(18, 104, w - 36, 6), tbtn=QPointF(w - 34, 32),
                    prev=QPointF(w / 2 - 80, 146), play=QPointF(w / 2, 146), next=QPointF(w / 2 + 80, 146))

    def paint_media(self, p, w, h):
        m = self.media or {}
        L, now = self.media_layout(w), time.time()
        draw_cover(p, L["cover"], self.cover, 12)
        put_text(p, QRectF(96, 20, w - 200, 22), m.get("title") or "", 16, WHITE, True)
        put_text(p, QRectF(96, 44, w - 200, 20), m.get("artist") or "", 14, GRAY)
        draw_wave(p, w - 62, 32, self.accent, m.get("playing"), now)
        tb = L["tbtn"]                                  # кнопка «таймер»
        p.setPen(NOPEN); p.setBrush(QColor(255, 159, 10, 60) if self.timer_end else QColor(255, 255, 255, 28))
        p.drawEllipse(tb, 16, 16)
        icon_timer(p, tb.x(), tb.y(), ORANGE if self.timer_end else WHITE)
        pos, dur = self.cur_pos(), m.get("dur", 0)
        bar = L["bar"]
        p.setPen(NOPEN); p.setBrush(QColor(255, 255, 255, 60)); p.drawRoundedRect(bar, 3, 3)
        if dur > 0:
            p.setBrush(QColor(255, 255, 255, 230))
            p.drawRoundedRect(QRectF(bar.x(), bar.y(), bar.width() * min(1, pos / dur), bar.height()), 3, 3)
            put_text(p, QRectF(w - 98, 114, 80, 16), "-" + fmt(dur - pos), 11, GRAY, False, AL.AlignRight | AL.AlignVCenter)
        put_text(p, QRectF(18, 114, 80, 16), fmt(pos), 11, GRAY)
        icon_skip(p, L["prev"].x(), L["prev"].y(), 22, -1)
        (icon_pause if m.get("playing") else icon_play)(p, L["play"].x(), L["play"].y(), 26)
        icon_skip(p, L["next"].x(), L["next"].y(), 22, 1)

    # --- таймер: идёт ---
    def paint_timer(self, p, w, h):
        left = max(0.0, (self.timer_end or 0) - time.time())
        icon_timer(p, 34, 48, ORANGE)
        put_text(p, QRectF(58, 22, w - 120, 46), fmt(left), 36, ORANGE, True)
        put_text(p, QRectF(60, 70, w - 130, 20), "Таймер", 14, GRAY)
        bar = QRectF(20, h - 22, w - 40, 5)
        p.setPen(NOPEN); p.setBrush(QColor(255, 255, 255, 50)); p.drawRoundedRect(bar, 2.5, 2.5)
        frac = left / self.timer_total if self.timer_total else 0
        p.setBrush(ORANGE); p.drawRoundedRect(QRectF(bar.x(), bar.y(), bar.width() * frac, 5), 2.5, 2.5)
        c = QPointF(w - 44, 50)
        p.setBrush(QColor(255, 69, 58, 70)); p.drawEllipse(c, 20, 20)
        p.setPen(round_pen(RED))
        p.drawLine(QPointF(c.x() - 6, c.y() - 6), QPointF(c.x() + 6, c.y() + 6))
        p.drawLine(QPointF(c.x() + 6, c.y() - 6), QPointF(c.x() - 6, c.y() + 6))

    # --- таймер: ввод минут ---
    @staticmethod
    def settimer_layout(w, h):
        cw, gap = (w - 36 - 3 * 10) / 4, 10
        return dict(field=QRectF(18, 44, w - 36 - 52, 38), ok=QPointF(w - 38, 63),
                    chips=[(QRectF(18 + i * (cw + gap), 94, cw, 24), m) for i, m in enumerate(TIMER_PRESETS)])

    def paint_settimer(self, p, w, h):
        L = self.settimer_layout(w, h)
        icon_timer(p, 30, 24, ORANGE)
        put_text(p, QRectF(48, 12, 160, 24), "Таймер", 14, GRAY)
        f = L["field"]
        p.setPen(NOPEN); p.setBrush(QColor(255, 255, 255, 28)); p.drawRoundedRect(f, 12, 12)
        put_text(p, QRectF(f.right() - 52, f.y(), 40, f.height()), "мин", 13, GRAY, False, AL.AlignRight | AL.AlignVCenter)
        ok = L["ok"]
        p.setPen(NOPEN); p.setBrush(GREEN if self.edit_minutes() > 0 else QColor(48, 209, 88, 70))
        p.drawEllipse(ok, 20, 20)
        icon_check(p, ok)
        for rect, m in L["chips"]:
            p.setPen(NOPEN); p.setBrush(QColor(255, 255, 255, 28)); p.drawRoundedRect(rect, 12, 12)
            put_text(p, rect, f"{m} мин", 12, WHITE, False, AL.AlignCenter)

    # ----- мышь -----
    def enterEvent(self, e):
        if self.panel and time.time() < self.panel_until:
            self.panel_until = float("inf")

    def leaveEvent(self, e):
        if self.panel and self.panel_until == float("inf"):
            self.panel_until = time.time() + (3.0 if self.panel == "settimer" else 1.2)

    def changeEvent(self, e):
        if (e.type() == QEvent.Type.ActivationChange and self.panel == "settimer"
                and not self.isActiveWindow() and time.time() - self.panel_opened > 0.5):
            QTimer.singleShot(0, self.close_panel)      # кликнули мимо — закрываем ввод
        super().changeEvent(e)

    def mousePressEvent(self, e):
        pt = e.position()
        if e.button() == Qt.MouseButton.RightButton:
            return self.show_menu(e.globalPosition().toPoint())
        if e.button() != Qt.MouseButton.LeftButton:
            return
        w, h = self.width(), self.height()
        if self.mode == "call":
            L = self.call_layout(w, h)
            if dist(pt, L["accept"]) < 26:
                self.answer_call(True)
            elif dist(pt, L["decline"]) < 26:
                self.answer_call(False)
        elif self.mode == "media":
            L = self.media_layout(w)
            hit = lambda k, r=24: dist(pt, L[k]) < r
            if hit("play"):
                self.worker.cmd("toggle")
            elif hit("prev"):
                self.worker.cmd("prev")
            elif hit("next"):
                self.worker.cmd("next")
            elif hit("tbtn", 20):
                self.set_panel("timer" if self.timer_end else "settimer")
            elif L["bar"].adjusted(0, -10, 0, 10).contains(pt):
                d = (self.media or {}).get("dur", 0)
                if d > 0:
                    r = min(1, max(0, (pt.x() - L["bar"].x()) / L["bar"].width()))
                    self.media["pos"], self.media_t = r * d, time.time()
                    self.worker.cmd("seek", r * d)
            else:
                self.close_panel()
        elif self.mode == "timer":
            if dist(pt, QPointF(w - 44, 50)) < 22:
                self.timer_end = None
            self.close_panel()
        elif self.mode == "settimer":
            L = self.settimer_layout(w, h)
            if dist(pt, L["ok"]) < 24:
                self.confirm_timer()
            else:
                for rect, m in L["chips"]:
                    if rect.contains(pt):
                        self.start_timer(m)
                        return self.close_panel()
                if pt.y() < 40:
                    self.close_panel()
        else:
            self.open_default_panel()

    def show_menu(self, pos):
        m = QMenu()
        m.setStyleSheet("QMenu{background:#1c1c1e;color:#fff;border:1px solid #3a3a3c;padding:4px}"
                        "QMenu::item{padding:6px 20px}QMenu::item:selected{background:#3a3a3c}")
        tm = m.addMenu("Таймер")
        for mins in (1, 5, 10, 15, 25, 45):
            tm.addAction(f"{mins} мин").triggered.connect(lambda checked=False, mm=mins: self.start_timer(mm))
        if self.timer_end:
            m.addAction("Отменить таймер").triggered.connect(lambda checked=False: setattr(self, "timer_end", None))
        test = m.addMenu("Тест звонка")
        for key, cfg in CALL_APPS.items():
            test.addAction(cfg["label"]).triggered.connect(lambda checked=False, k=key: self.demo_call(k))
        a = m.addAction("Скрывать, когда пусто")
        a.setCheckable(True)
        a.setChecked(self.hide_idle)
        a.toggled.connect(lambda v: setattr(self, "hide_idle", v))
        if sys.platform == "win32":
            au = m.addAction("Запускать вместе с Windows")
            au.setCheckable(True)
            au.setChecked(autostart_enabled())
            au.toggled.connect(set_autostart)
        m.addSeparator()
        m.addAction("Выход").triggered.connect(QApplication.quit)
        m.exec(pos)

    def demo_call(self, app="discord"):
        cfg = CALL_APPS[app]
        self.on_call(dict(app=app, label=cfg["label"], name="Tim Cook", avatar=None))


def main():
    if "--install-autostart" in sys.argv or "--remove-autostart" in sys.argv:
        set_autostart("--install-autostart" in sys.argv)
        return
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    lock = QLockFile(str(Path(tempfile.gettempdir()) / "dynamic_island_pc.lock"))
    if not lock.tryLock(100):
        print("Остров уже запущен")
        return
    island = Island()
    island.show()
    if "--demo-call" in sys.argv:
        QTimer.singleShot(2000, island.demo_call)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
