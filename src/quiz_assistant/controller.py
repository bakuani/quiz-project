import asyncio
import concurrent.futures
import threading
import time
from pathlib import Path

from PySide6.QtCore import QMimeData, QObject, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from . import win32
from .automation import AutomationBroker, capture_image
from .codex_client import analyze_codex
from .config import api_key, save_settings
from .hotkeys import Hotkeys
from .llm import analyze, demo_answer
from .local_model import LocalModel, needs_image
from .mapping import hover_notice, map_answers, same_question
from .models import Rect, Session, State
from .overlay import CursorOverlay
from .settings_ui import SettingsDialog
from .typing_mode import TypingMode


class Runtime:
    def __init__(self):
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, name="analysis", daemon=True)
        self.thread.start()
        self.analysis_lock = asyncio.Lock()

    def submit(self, coroutine):
        return asyncio.run_coroutine_threadsafe(coroutine, self.loop)

    def close(self):
        async def cancel_all():
            tasks = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

        try:
            self.submit(cancel_all()).result(timeout=6)
        except (TimeoutError, concurrent.futures.CancelledError):
            pass
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(timeout=2)


class Controller(QObject):
    event = Signal(int, str, object)

    def __init__(self, app, settings):
        super().__init__()
        self.app, self.settings = app, settings
        self.typing = TypingMode()
        self.session = Session()
        self.enabled, self.ai_input, self.closing = True, False, False
        self.snapshot, self.regions, self.future = None, [], None
        self.corner, self.manual = None, None
        self.valid_until, self.ready_at, self.last_probe = 0, 0, 0
        self.checking = False
        self.last_notice = ""
        self.last_answer = None
        self.last_review = ""
        self.last_match = False
        self.runtime, self.broker = Runtime(), AutomationBroker()
        self.local_model = LocalModel()
        self.event.connect(self.receive)
        self.overlay = CursorOverlay(settings)
        pix = QPixmap(32, 32)
        pix.fill(QColor("#234052"))
        painter = QPainter(pix)
        painter.setPen(QColor("#a2d5eb"))
        painter.drawText(pix.rect(), 0x84, "Q")
        painter.end()
        self.tray = QSystemTrayIcon(QIcon(pix), self)
        menu = QMenu()
        self.status_action = menu.addAction("IDLE · DEMO")
        self.status_action.setEnabled(False)
        self.notice_action = menu.addAction("")
        self.notice_action.setEnabled(False)
        self.notice_action.setVisible(False)
        menu.addAction("Настройки…", self.open_settings)
        menu.addAction("Открыть учебную DEMO-страницу", self.open_demo)
        menu.addAction("Включить / выключить", lambda: self.command("toggle"))
        menu.addAction("Сброс / отмена", lambda: self.command("reset"))
        menu.addAction("Сброс ручной области", self.clear_manual)
        menu.addAction("Выход", app.quit)
        self.tray.setContextMenu(menu)
        self.menu = menu
        self.tray.show()
        self.hotkeys = Hotkeys(self.command)
        app.installNativeEventFilter(self.hotkeys)
        try:
            self.hotkeys.configure(settings.hotkeys)
        except Exception as error:
            self.notify(str(error))
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(33)
        self.dialog = None
        self.paste_pending = False
        self.paste_token = 0
        self.clipboard_backup = None
        self.update_status()
        app.aboutToQuit.connect(self.close)

    def notify(self, message):
        self.last_notice = message
        self.update_status()
        self.overlay.flash_error()

    def update_status(self):
        text = f"{self.session.state} · {'DEMO' if self.settings.demo else self.settings.provider.upper()} · "
        text += "AI INPUT" if self.ai_input else "NORMAL"
        if not self.enabled:
            text += " · OFF"
        self.status_action.setText(text)
        self.tray.setToolTip((text + ("\n" + self.last_notice if self.last_notice else ""))[:250])
        self.notice_action.setText(self.last_notice)
        self.notice_action.setVisible(bool(self.last_notice))

    def reset(self, state=State.IDLE):
        if self.future:
            self.future.cancel()
            self.future = None
        if hasattr(self, "typing"):
            self.typing.close()
        generation = self.session.reset(state)
        self.snapshot, self.regions, self.valid_until = None, [], 0
        self.ai_input = False
        self.paste_pending = False
        self.paste_token += 1
        self.overlay.until = 0
        self.last_notice = "Вопрос или окно изменились. Повторите NumPad 1" if state == State.STALE else ""
        self.update_status()
        return generation

    def clear_manual(self):
        self.manual, self.corner = None, None
        self.reset()

    def command(self, name):
        if self.closing:
            return
        if name == "toggle":
            try:
                self.hotkeys.configure(self.settings.hotkeys, not self.enabled)
                self.enabled = not self.enabled
                self.reset()
            except Exception as error:
                self.notify(str(error))
            return
        if not self.enabled:
            return
        if name == "reset":
            self.reset()
        elif name in {"corner1", "corner2"}:
            hwnd, point = win32.foreground(), win32.cursor()
            if not hwnd or not win32.window_rect(hwnd).contains(*point):
                self.notify("Укажите угол в активном окне")
                return
            if name == "corner1":
                self.corner = (hwnd, point)
                self.reset()
            elif self.corner and self.corner[0] == hwnd:
                x, y = self.corner[1]
                self.manual = (
                    hwnd,
                    [min(x, point[0]), min(y, point[1]), abs(point[0] - x), abs(point[1] - y)],
                )
                self.reset()
            else:
                self.notify("Сначала задайте первый угол Ctrl+Shift+F8")
                return
            self.overlay.flash(self.settings.ready_color, text="Угол области задан", symbol="+")
        elif name in {"analyze", "selection", "choices"}:
            self.start_analysis(selection=name == "selection", choices=name == "choices")
        elif name == "copy":
            answer = self.session.answer
            if self.session.state != State.READY or not answer or not answer.text_answer:
                self.notify("Нет готового текстового ответа")
                return
            self.stop_typing()
            self.restore_clipboard()
            QApplication.clipboard().setText(answer.text_answer)
            self.last_notice = "Ответ скопирован. Вставьте его через Ctrl+V"
            self.overlay.flash(self.settings.ready_color)
            self.update_status()
        elif name == "mode":
            if self.ai_input:
                self.stop_typing()
            elif self.session.state != State.READY or not self.session.answer.text_answer:
                self.notify("Сначала получите текстовый ответ через NumPad 1")
            elif self.snapshot:
                self.typing.close()
                self.check_editor(arm=True)
        elif name == "paste":
            self.start_paste()

    def start_analysis(self, selection=False, choices=False):
        # Repeated hotkeys cancel the previous request. Only one network task remains active.
        hwnd, point = win32.foreground(), win32.cursor()
        generation = self.reset(State.CAPTURING)
        manual = self.manual[1] if self.manual and self.manual[0] == hwnd else None
        settings = self.settings.model_copy(deep=True)
        desktop_crop = not (selection or choices) and not win32.is_browser(hwnd)
        if desktop_crop and not manual:
            self.receive(generation, "error", "Выделите вопрос и нажмите NumPad 4 или задайте границы F8/F9")
            return

        async def work():
            try:
                if choices:
                    snapshot = await asyncio.to_thread(self.broker.call, "choices", hwnd=hwnd)
                    settings.instructions += "\nAnswer this choice question. Select all correct options when multiple answers are requested."
                elif selection:
                    text = await asyncio.to_thread(self.broker.call, "selection", hwnd=hwnd)
                    if not text:
                        raise RuntimeError("Выделите текст вопроса (до 8000 знаков) и нажмите NumPad 4")
                    snapshot = {
                        "hwnd": hwnd,
                        "point": [0, 0],
                        "rect": [0, 0, 1, 1],
                        "nodes": [{"kind": "TextControl", "name": text, "rect": [0, 0, 1, 1]}],
                    }
                elif desktop_crop:
                    if not settings.image_enabled:
                        raise RuntimeError("Включите снимки или выделите текст и нажмите NumPad 4")
                    crop = Rect(*manual).intersect(win32.window_rect(hwnd))
                    if not crop or min(crop.width, crop.height) < 20:
                        raise RuntimeError("Задайте область вопроса заново")
                    snapshot = {
                        "hwnd": hwnd,
                        "point": point,
                        "nodes": [],
                        "rect": [crop.x, crop.y, crop.width, crop.height],
                    }
                else:
                    snapshot = await asyncio.to_thread(
                        self.broker.call, "snapshot", hwnd=hwnd, point=point, manual=manual
                    )
                if selection or desktop_crop:
                    snapshot["free_response"] = True
                    settings.instructions += (
                        "\nReturn a complete plain-text answer in text."
                        if settings.provider == "local"
                        else "\nReturn a complete plain-text long_text answer in text_answer, with no options."
                    )
                image = None
                if (
                    not selection
                    and not choices
                    and settings.image_enabled
                    and (settings.provider != "local" or needs_image(snapshot))
                ):
                    if win32.foreground() != hwnd:
                        raise RuntimeError("Активное окно изменилось до снимка")
                    image = await asyncio.to_thread(
                        capture_image,
                        Rect(*snapshot["rect"]),
                        min(896, settings.image_max_edge)
                        if settings.provider == "local"
                        else settings.image_max_edge,
                    )
                    if win32.foreground() != hwnd:
                        raise RuntimeError("Активное окно изменилось во время снимка")
                mode = None
                if settings.provider == "local" and not settings.demo:
                    mode = "LOCAL · анализ изображения" if image else "LOCAL · анализ текста"
                self.event.emit(generation, "analyzing", mode)
                if settings.demo:
                    answer = demo_answer(snapshot)
                elif settings.provider == "local":
                    async with self.runtime.analysis_lock:
                        answer = await self.local_model.analyze(settings, snapshot, image)
                elif settings.provider == "codex":
                    async with self.runtime.analysis_lock:
                        answer = await analyze_codex(settings, snapshot, image)
                else:
                    key = await asyncio.to_thread(api_key)
                    if not key:
                        raise RuntimeError("API-ключ отсутствует: откройте настройки")
                    answer = await analyze(settings, key, snapshot, image)
                if choices and not answer.selected_option_ids:
                    raise RuntimeError("Не удалось определить варианты. Повторите выделение или NumPad 1")
                if answer.text_answer:
                    self.event.emit(generation, "result", (snapshot, answer))
                    return
                if snapshot.get("free_response"):
                    raise RuntimeError("Модель не вернула текстовый ответ")
                check = await asyncio.to_thread(
                    self.broker.call,
                    "choices" if choices else "snapshot",
                    hwnd=hwnd,
                    point=snapshot["point"],
                    manual=snapshot["manual"],
                    validate=True,
                )
                if not same_question(snapshot, check, answer):
                    self.event.emit(generation, "stale", None)
                else:
                    self.event.emit(generation, "result", (check, answer))
            except asyncio.CancelledError:
                raise
            except Exception as error:
                self.event.emit(generation, "error", self.safe_error(error))

        self.future = self.runtime.submit(work())

    @staticmethod
    def safe_error(error):
        from openai import APIConnectionError, APIStatusError, APITimeoutError
        from pydantic import ValidationError

        if isinstance(error, APITimeoutError):
            return "API: превышено время ожидания"
        if isinstance(error, APIConnectionError):
            return "API: ошибка соединения"
        if isinstance(error, APIStatusError):
            if error.status_code == 429 and error.code in {"credit_balance_exhausted", "insufficient_quota"}:
                return "API: нет доступных кредитов. Выберите Codex для работы через подписку ChatGPT"
            return (
                f"API HTTP {error.status_code}: проверьте ключ, лимиты, модель и поддержку json_schema/Vision"
            )
        if isinstance(error, ValidationError):
            return "Ответ модели не прошёл проверку структуры"
        if isinstance(error, (RuntimeError, ValueError)):
            # Only locally authored RuntimeErrors are shown. SDK payloads are handled above.
            return str(error)[:180]
        return "Не удалось выполнить операцию; проверьте настройки и UI Automation"

    def receive(self, generation, kind, payload):
        if kind == "probe_done":
            self.checking = False
            return
        if self.closing or generation != self.session.generation:
            return
        if kind == "analyzing":
            self.session.transition(generation, State.ANALYZING)
            if payload:
                self.last_notice = payload
        elif kind == "error":
            self.session.transition(generation, State.ERROR)
            self.regions, self.valid_until = [], 0
            self.update_status()
            self.notify(payload)
            return
        elif kind == "stale":
            failed_analysis = self.session.state == State.ANALYZING
            self.reset(State.STALE)
            if failed_analysis:
                self.overlay.flash_error()
        elif kind == "result":
            snapshot, answer = payload
            self.last_answer = answer
            self.snapshot = snapshot
            self.regions = map_answers(
                answer, snapshot["nodes"], Rect(*snapshot["rect"]), self.settings.mapping_mode
            )
            self.last_review = hover_notice(answer, self.regions)
            self.session.transition(generation, State.READY, answer)
            self.valid_until = time.monotonic() + 1
            self.ready_at = time.monotonic()
            self.last_notice = self.last_review
            if answer.text_answer:
                self.last_notice = (
                    "Текст готов. Щёлкните в поле и нажмите NumPad 2 или скопируйте через NumPad 5"
                )
            elif answer.selected_option_ids and not self.last_notice:
                self.last_notice = f"Выбрано вариантов: {len(answer.selected_option_ids)}"
            if self.last_review or not (answer.text_answer or answer.selected_option_ids):
                self.overlay.flash_error()
            else:
                self.overlay.flash(self.settings.ready_color, 0.65, text="", symbol="")
        elif kind == "validated":
            if payload["signature"] != self.snapshot["signature"]:
                self.snapshot = payload
                self.regions = map_answers(
                    self.session.answer, payload["nodes"], Rect(*payload["rect"]), self.settings.mapping_mode
                )
                self.last_notice = hover_notice(self.session.answer, self.regions)
                if self.last_notice and not self.last_review:
                    self.overlay.flash_error()
                self.last_review = self.last_notice
            self.valid_until = time.monotonic() + 1
        elif kind == "editor":
            serial, arm, hwnd, identity = payload
            if serial != self.typing.serial:
                return
            self.typing.checking = False
            if arm:
                if not identity or not self.snapshot or win32.foreground() != hwnd:
                    self.notify("Поле не распознано. NumPad 5 копирует ответ для вставки через Ctrl+V")
                    return
                try:
                    self.typing.arm(hwnd, identity, self.session.answer.text_answer)
                except OSError:
                    self.notify("Не удалось включить набор по клавишам")
                    return
                self.ai_input = True
                self.last_notice = ""
                self.overlay.flash("#b4a0da", 1.5)
            else:
                previous = self.typing.position
                try:
                    if not self.typing.flush(identity):
                        self.stop_typing()
                    elif self.typing.position > previous:
                        self.ready_at = self.typing.checked
                except (OSError, RuntimeError):
                    self.stop_typing()
                    self.notify("Редактор не принял ввод")
        elif kind == "paste_checked":
            token, identity = payload
            if token == self.paste_token:
                self.finish_paste(identity and identity == self.typing.target)
        self.update_status()

    def tick(self):
        now = time.monotonic()
        ready = self.session.state in {State.READY, State.NEEDS_REVIEW}
        if ready and self.snapshot:
            if now - self.ready_at > self.settings.result_ttl_seconds:
                self.reset(State.STALE)
            elif self.session.answer.text_answer:
                if self.ai_input and win32.foreground() != self.typing.hwnd:
                    self.stop_typing()
            elif win32.foreground() != self.snapshot["hwnd"]:
                self.reset(State.STALE)
            elif not self.checking and now - self.last_probe >= 0.25:
                self.checking, self.last_probe = True, now
                generation, snapshot = self.session.generation, self.snapshot
                answer = self.session.answer

                async def validate():
                    try:
                        fresh = await asyncio.to_thread(
                            self.broker.call,
                            "choices" if snapshot.get("selected_choices") else "snapshot",
                            hwnd=snapshot["hwnd"],
                            point=snapshot["point"],
                            manual=snapshot["manual"],
                            validate=True,
                        )
                        self.event.emit(
                            generation,
                            "validated" if same_question(snapshot, fresh, answer) else "stale",
                            fresh,
                        )
                    except Exception:
                        self.event.emit(generation, "stale", None)

                future = self.runtime.submit(validate())
                # QObject signal ensures bookkeeping remains in GUI thread.
                future.add_done_callback(lambda _: self.event.emit(-1, "probe_done", None))
        if self.ai_input:
            if self.typing.cancelled:
                self.stop_typing()
            elif (
                not self.paste_pending
                and not self.typing.checking
                and (self.typing.pending or now - self.typing.checked >= 0.12)
            ):
                self.check_editor()
        point = win32.cursor()
        match = (
            self.session.state == State.READY
            and now < self.valid_until
            and any(
                r.selected_by_model and r.mapping_confidence >= 0.99 and r.rect.contains(*point)
                for r in self.regions
            )
        )
        self.overlay.tick(
            match, self.session.state == State.ANALYZING, self.settings.demo, self.settings.provider
        )
        self.last_match = match

    def stop_typing(self):
        self.typing.close()
        self.paste_token += 1
        self.paste_pending = self.ai_input = False
        self.overlay.until = 0
        self.update_status()

    def check_editor(self, arm=False):
        self.typing.checking = True
        generation, serial = self.session.generation, self.typing.serial
        hwnd = win32.foreground() if arm else self.typing.hwnd

        async def check():
            try:
                identity = await asyncio.to_thread(self.broker.call, "focused", hwnd=hwnd)
            except Exception:
                identity = False
            self.event.emit(generation, "editor", (serial, arm, hwnd, identity))

        self.runtime.submit(check())

    def start_paste(self):
        answer = self.session.answer
        if (
            not self.ai_input
            or self.session.state != State.READY
            or not answer
            or not answer.text_answer
            or not self.snapshot
            or self.paste_pending
            or self.clipboard_backup is not None
        ):
            self.notify("Вставка: нужны READY, текстовый ответ и AI INPUT")
            return
        if self.typing.pending:
            self.notify("Дождитесь завершения текущего ввода")
            return
        self.paste_pending = True
        self.paste_token += 1
        self.paste_deadline = time.monotonic() + 2
        self.wait_release(self.paste_token)

    def wait_release(self, token):
        if not self.paste_pending or token != self.paste_token:
            return
        # Do not synthesize Ctrl+V while the user's Shift/Ctrl/V are still held.
        if any(win32.user.GetAsyncKeyState(k) & 0x8000 for k in (0x10, 0x11, 0x12, 0x56, 0x5B, 0x5C)):
            if time.monotonic() < self.paste_deadline:
                QTimer.singleShot(25, lambda: self.wait_release(token))
            else:
                self.paste_pending = False
                self.notify("Отпустите сочетание вставки и повторите")
            return
        if not self.snapshot:
            self.paste_pending = False
            return
        hwnd, generation = self.typing.hwnd, self.session.generation

        async def check():
            try:
                focused = await asyncio.to_thread(self.broker.call, "focused", hwnd=hwnd)
                self.event.emit(generation, "paste_checked", (token, focused))
            except Exception:
                self.event.emit(generation, "paste_checked", (token, False))

        self.runtime.submit(check())

    def finish_paste(self, focused):
        self.paste_pending = False
        if not focused or not self.snapshot or not self.ai_input or self.session.state != State.READY:
            self.notify("Вставка отменена: выберите поле ответа")
            return
        if win32.foreground() != self.typing.hwnd:
            self.notify("Вставка отменена: фокус изменился")
            return
        if any(win32.user.GetAsyncKeyState(k) & 0x8000 for k in (0x10, 0x11, 0x12, 0x56)):
            self.notify("Вставка отменена: нажата клавиша модификатора")
            return
        clipboard = QApplication.clipboard()
        backup = QMimeData()
        original = clipboard.mimeData()
        if original:
            for fmt in original.formats():
                backup.setData(fmt, original.data(fmt))
        self.clipboard_backup = backup
        self.inserted_text = self.session.answer.text_answer.replace("\r\n", "\n")[self.typing.position :]
        try:
            clipboard.setText(self.inserted_text)
            win32.paste_keys(self.typing.hwnd)
        except Exception:
            self.restore_clipboard()
            self.notify("Не удалось вставить текст; проверьте поле вручную")
            return
        QTimer.singleShot(1000, self.restore_clipboard)
        self.stop_typing()

    def restore_clipboard(self):
        if self.clipboard_backup:
            clipboard = QApplication.clipboard()
            if clipboard.text() == self.inserted_text:
                clipboard.setMimeData(self.clipboard_backup)
            self.clipboard_backup = None

    def open_demo(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(__file__).parent / "resources" / "demo.html")))

    def open_settings(self):
        if self.dialog and self.dialog.isVisible():
            self.dialog.raise_()
            self.dialog.activateWindow()
            return
        self.dialog = SettingsDialog(self.settings, self.apply_settings, self.last_answer, self.last_review)
        self.dialog.show()

    def apply_settings(self, settings, key, delete_key):
        import keyring

        self.hotkeys.configure(settings.hotkeys, self.enabled)
        try:
            win32.set_autostart(settings.autostart)
            if delete_key:
                try:
                    keyring.delete_password("AIQuizAssistant", "api")
                except keyring.errors.PasswordDeleteError:
                    pass
            if key:
                keyring.set_password("AIQuizAssistant", "api", key)
            save_settings(settings)
        except Exception:
            self.hotkeys.configure(self.settings.hotkeys, self.enabled)
            win32.set_autostart(self.settings.autostart)
            raise
        if self.settings.provider == "local" and (settings.demo or settings.provider != "local"):

            async def release_local():
                async with self.runtime.analysis_lock:
                    await asyncio.to_thread(self.local_model.close)

            self.runtime.submit(release_local())
        self.settings = settings
        self.overlay.settings = settings
        self.reset()

    def close(self):
        self.closing = True
        self.timer.stop()
        self.hotkeys.close()
        self.reset()
        self.restore_clipboard()
        self.runtime.close()
        self.local_model.close()
        self.broker.close()
        self.overlay.close()
        self.tray.hide()
