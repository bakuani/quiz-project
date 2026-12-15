import sys


def main():
    if sys.platform != "win32":
        raise SystemExit("GUI requires Windows 10/11. Core tests can run on other platforms.")
    from .win32 import dpi_awareness

    dpi_awareness()
    from PySide6.QtCore import QTimer
    from PySide6.QtNetwork import QLocalServer, QLocalSocket
    from PySide6.QtWidgets import QApplication, QMessageBox

    from .config import load_settings
    from .controller import Controller

    if "--local-smoke-test" in sys.argv:
        import asyncio

        from .config import Settings
        from .local_model import LocalModel

        async def check_local():
            local = LocalModel()
            try:
                snapshot = {
                    "nodes": [
                        {"kind": "TextControl", "name": "Сколько будет 6 × 7? Только число."},
                        {"kind": "EditControl", "name": "", "editor": True},
                    ]
                }
                answer = await local.analyze(Settings(provider="local", demo=False), snapshot)
                return 0 if answer.text_answer == "42" else 2
            except Exception:
                return 3
            finally:
                local.close()

        sys.exit(asyncio.run(check_local()))

    app = QApplication(sys.argv)
    app.setApplicationName("AI Quiz Assistant")
    app.setQuitOnLastWindowClosed(False)
    socket = QLocalSocket()
    socket.connectToServer("AIQuizAssistant-v1")
    if socket.waitForConnected(200):
        return
    server = QLocalServer()
    server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
    QLocalServer.removeServer("AIQuizAssistant-v1")
    if not server.listen("AIQuizAssistant-v1"):
        raise SystemExit("Cannot acquire application instance lock")
    try:
        settings = load_settings()
    except Exception:
        QMessageBox.critical(
            None,
            "AI Quiz Assistant",
            "Некорректный settings.json. Исправьте или переименуйте файл в %LOCALAPPDATA%/AIQuizAssistant.",
        )
        return
    controller = Controller(app, settings)

    def accept_local_clients():
        while server.hasPendingConnections():
            client = server.nextPendingConnection()

            def respond(client=client):
                import json
                import time

                from .win32 import cursor, foreground

                command = bytes(client.readAll()).strip()
                if command != b"status":
                    client.disconnectFromServer()
                    return
                data = {
                    "cursor": cursor(),
                    "foreground": foreground(),
                    "overlay_visible": controller.overlay.isVisible(),
                    "overlay_color": getattr(controller.overlay, "paint_color", None),
                    "state": controller.session.state.value,
                    "match": controller.last_match,
                    "geometry_valid": time.monotonic() < controller.valid_until,
                    "notice": controller.last_notice,
                    "regions": [
                        {
                            "rect": [r.rect.x, r.rect.y, r.rect.width, r.rect.height],
                            "selected": r.selected_by_model,
                        }
                        for r in controller.regions
                    ],
                }
                client.write(json.dumps(data).encode() + b"\n")
                client.flush()
                client.disconnectFromServer()

            client.readyRead.connect(respond)
            client.disconnected.connect(client.deleteLater)

    server.newConnection.connect(accept_local_clients)
    # Retain controller and server throughout the event loop.
    app._controller = controller
    app._server = server
    if "--smoke-test" in sys.argv:
        import asyncio

        future = controller.runtime.submit(asyncio.to_thread(controller.broker.call, "focused", hwnd=0))

        def finish_smoke():
            if not future.done():
                QTimer.singleShot(50, finish_smoke)
                return
            try:
                success = future.result() is False
            except Exception:
                success = False
            app.exit(0 if success else 2)

        QTimer.singleShot(100, finish_smoke)
    sys.exit(app.exec())
