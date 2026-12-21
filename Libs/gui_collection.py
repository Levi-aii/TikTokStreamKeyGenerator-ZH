"""Keep Python cycle collection on the Qt GUI thread."""
import gc
from PySide6.QtCore import QObject, QThread, QTimer
from PySide6.QtWidgets import QApplication


class GuiCollector(QObject):
    def __init__(self, app):
        super().__init__(app)
        self.was_enabled = gc.isenabled()
        gc.disable()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.collect)
        self.timer.start(5000)

    def collect(self):
        app = QApplication.instance()
        if app is not None and QThread.currentThread() == app.thread():
            gc.collect()

    def stop(self):
        self.timer.stop()
        self.collect()
        if self.was_enabled:
            gc.enable()


def install_gui_collector(app):
    if not hasattr(app, '_gui_collector'):
        app._gui_collector = GuiCollector(app)
    return app._gui_collector
