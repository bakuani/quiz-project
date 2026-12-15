import json

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
)

from .config import Settings


class SettingsDialog(QDialog):
    def __init__(self, settings, apply_callback, answer=None, review=""):
        super().__init__()
        self.setWindowTitle("AI Quiz Assistant — настройки")
        self.resize(660, 650)
        self.callback = apply_callback
        layout = QFormLayout(self)
        info = QLabel(
            "LOCAL работает на этом компьютере без интернета. DEMO использует готовые примеры.\n"
            "API и Codex отправляют текст и изображение вопроса в облако."
        )
        info.setWordWrap(True)
        layout.addRow(info)
        self.demo = QCheckBox("DEMO (без API)")
        self.demo.setChecked(settings.demo)
        layout.addRow(self.demo)
        self.provider = QComboBox()
        self.provider.addItem("LOCAL — Qwen3-VL 4B на этом компьютере", "local")
        self.provider.addItem("Codex — подписка ChatGPT, без API-ключа", "codex")
        self.provider.addItem("OpenAI-compatible API — отдельный ключ", "api")
        self.provider.setCurrentIndex(self.provider.findData(settings.provider))
        layout.addRow("Источник ответов", self.provider)
        self.key = QLineEdit()
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        self.key.setPlaceholderText("Оставьте пустым, чтобы сохранить ключ Windows Credential Manager")
        layout.addRow("Новый API-ключ", self.key)
        self.delete_key = QCheckBox("Удалить сохранённый API-ключ")
        layout.addRow(self.delete_key)
        data = settings.model_dump(exclude={"demo", "provider"})
        self.editor = QPlainTextEdit(json.dumps(data, ensure_ascii=False, indent=2))
        layout.addRow("Параметры JSON", self.editor)
        if answer:
            from .mapping import answer_summary

            summary = QLabel("Модель предложила: " + answer_summary(answer))
            summary.setWordWrap(True)
            summary.setTextFormat(Qt.TextFormat.PlainText)
            layout.addRow(summary)
            if review:
                reason = QLabel(review)
                reason.setWordWrap(True)
                reason.setTextFormat(Qt.TextFormat.PlainText)
                layout.addRow(reason)
            result = QPlainTextEdit(answer.model_dump_json(indent=2))
            result.setReadOnly(True)
            result.setMaximumHeight(150)
            layout.addRow("Последний ответ (может быть устаревшим)", result)
        self.error = QLabel()
        self.error.setWordWrap(True)
        layout.addRow(self.error)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)

    def save(self):
        try:
            data = json.loads(self.editor.toPlainText())
            data["demo"] = self.demo.isChecked()
            data["provider"] = self.provider.currentData()
            settings = Settings.model_validate(data)
            self.callback(settings, self.key.text(), self.delete_key.isChecked())
        except Exception:
            self.error.setText(
                "Не удалось сохранить. Проверьте JSON, URL, цвета, горячие клавиши и доступ к Credential Manager."
            )
            return
        self.accept()
