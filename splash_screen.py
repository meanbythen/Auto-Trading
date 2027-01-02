"""
启动画面：双击程序后最早显示的独立窗口，告诉用户「正在正常启动」。

放在项目根目录、不 import src 里的任何模块，避免为了弹这个窗口先去加载配置/页面；
只用 PySide6 自带控件自绘深色卡片 + 忙碌进度条 + 状态文字，主窗口出来后关闭。
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

WINDOW_W = 560
WINDOW_H = 320
TITLE = "Auto-Trading"
SUBTITLE = "期货自动交易台"


def _resource_roots() -> list[Path]:
    roots: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        roots.append(Path(meipass))
    roots.append(Path(__file__).resolve().parent)
    return roots


def _read_version() -> str:
    for root in _resource_roots():
        try:
            text = (root / "VERSION").read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if text:
            return text
    return ""


def _icon_file() -> Path | None:
    for root in _resource_roots():
        path = root / "assets" / "icon" / "app.png"
        if path.exists():
            return path
    return None


class SplashHandle:
    """启动画面句柄：更新状态文字、关闭。所有方法出错都不挡正常启动。"""

    def __init__(self, widget: Any) -> None:
        self._widget = widget

    @property
    def status_text(self) -> str:
        try:
            return str(self._widget.status_text)
        except Exception:  # noqa: BLE001
            return ""

    def is_visible(self) -> bool:
        try:
            return bool(self._widget.isVisible())
        except Exception:  # noqa: BLE001
            return False

    def set_status(self, text: str) -> None:
        try:
            self._widget.set_status(text)
        except Exception:  # noqa: BLE001
            pass

    def finish(self, window: Any = None) -> None:
        """主窗口已显示后调用：先让主窗口到前面，再关启动画面。"""
        try:
            if window is not None:
                window.raise_()
                window.activateWindow()
        except Exception:  # noqa: BLE001
            pass
        self.close()

    def close(self) -> None:
        try:
            self._widget.close()
        except Exception:  # noqa: BLE001
            pass


def show_splash() -> SplashHandle | None:
    """创建并立即显示启动画面；Qt 不可用时返回 None，程序照常继续启动。"""
    try:
        from PySide6.QtCore import QEventLoop, Qt, QTimer
        from PySide6.QtGui import (
            QColor,
            QFont,
            QLinearGradient,
            QPainter,
            QPainterPath,
            QPen,
            QPixmap,
        )
        from PySide6.QtWidgets import QApplication, QWidget
    except Exception:  # noqa: BLE001
        return None

    app = QApplication.instance() or QApplication(sys.argv)
    try:
        app.setApplicationName("Auto-Trading")
    except Exception:  # noqa: BLE001
        pass

    version = _read_version()
    icon_file = _icon_file()

    class StartupSplash(QWidget):
        def __init__(self) -> None:
            super().__init__(None)
            self.setWindowFlags(
                Qt.WindowType.FramelessWindowHint
                | Qt.WindowType.WindowStaysOnTopHint
                | Qt.WindowType.SplashScreen
            )
            self.setFixedSize(WINDOW_W, WINDOW_H)
            self.status_text = "正在启动…"
            self._phase = 0
            self._icon = QPixmap(str(icon_file)) if icon_file is not None else QPixmap()
            self._timer = QTimer(self)
            self._timer.timeout.connect(self._tick)
            self._timer.start(40)
            self._center_on_screen()

        def _center_on_screen(self) -> None:
            try:
                screen = QApplication.primaryScreen()
                if screen is not None:
                    geo = screen.availableGeometry()
                    self.move(
                        geo.x() + max(0, (geo.width() - self.width()) // 2),
                        geo.y() + max(0, (geo.height() - self.height()) // 2),
                    )
            except Exception:  # noqa: BLE001
                pass

        def _tick(self) -> None:
            self._phase = (self._phase + 1) % 90
            self.update()

        def set_status(self, text: str) -> None:
            if text:
                self.status_text = str(text)
            self.update()
            try:
                app.processEvents(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)
            except Exception:  # noqa: BLE001
                pass

        def closeEvent(self, event: Any) -> None:  # noqa: N802 - Qt 命名
            try:
                self._timer.stop()
            except Exception:  # noqa: BLE001
                pass
            super().closeEvent(event)

        def paintEvent(self, _event: Any) -> None:  # noqa: N802 - Qt 命名
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            rect = self.rect()
            # 深色底 + 细边，和主界面深色研究台一个调子。
            bg = QLinearGradient(0, 0, rect.width(), rect.height())
            bg.setColorAt(0.0, QColor("#151922"))
            bg.setColorAt(1.0, QColor("#1c2230"))
            path = QPainterPath()
            path.addRoundedRect(rect.adjusted(1, 1, -1, -1), 14, 14)
            painter.fillPath(path, bg)
            painter.setPen(QPen(QColor("#2b3444"), 1))
            painter.drawPath(path)

            # 图标 + 标题
            x = 40
            y = 44
            if not self._icon.isNull():
                scaled = self._icon.scaled(
                    56,
                    56,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
                painter.drawPixmap(x, y, scaled)
                x += scaled.width() + 16
            else:
                x += 8
            painter.setPen(QPen(QColor("#f2f5fa")))
            title_font = QFont()
            title_font.setPointSize(22)
            title_font.setBold(True)
            painter.setFont(title_font)
            painter.drawText(x, y + 30, TITLE)
            painter.setPen(QPen(QColor("#9aa7bd")))
            sub_font = QFont()
            sub_font.setPointSize(10)
            painter.setFont(sub_font)
            painter.drawText(x, y + 52, SUBTITLE)
            if version:
                painter.setPen(QPen(QColor("#6f7d95")))
                painter.drawText(
                    rect.width() - 40 - 90, y + 22, 90, 22,
                    Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                    f"v{version}",
                )

            # 分隔线
            painter.setPen(QPen(QColor("#2b3444"), 1))
            painter.drawLine(40, 132, rect.width() - 40, 132)

            # 状态文字
            painter.setPen(QPen(QColor("#c9d4e5")))
            status_font = QFont()
            status_font.setPointSize(10)
            painter.setFont(status_font)
            painter.drawText(
                40, 152, rect.width() - 80, 24,
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                self.status_text,
            )

            # 忙碌进度条：底槽 + 来回滑动的亮条，不做假百分比。
            bar_x = 40
            bar_y = 242
            bar_w = rect.width() - 80
            bar_h = 6
            track = QPainterPath()
            track.addRoundedRect(bar_x, bar_y, bar_w, bar_h, 3, 3)
            painter.fillPath(track, QColor("#2a3344"))
            seg_w = 150
            span = max(1, bar_w - seg_w)
            t = self._phase / 90.0
            pos = t * 2.0
            if pos > 1.0:
                pos = 2.0 - pos
            seg_x = bar_x + int(pos * span)
            seg = QPainterPath()
            seg.addRoundedRect(seg_x, bar_y, seg_w, bar_h, 3, 3)
            glow = QLinearGradient(seg_x, 0, seg_x + seg_w, 0)
            glow.setColorAt(0.0, QColor("#2f7cf6"))
            glow.setColorAt(0.5, QColor("#64b5ff"))
            glow.setColorAt(1.0, QColor("#2f7cf6"))
            painter.fillPath(seg, glow)

            painter.setPen(QPen(QColor("#5c6b85")))
            foot_font = QFont()
            foot_font.setPointSize(8)
            painter.setFont(foot_font)
            painter.drawText(
                40, 266, rect.width() - 80, 20,
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                "正在加载，请稍候…",
            )
            painter.end()

    try:
        widget = StartupSplash()
        widget.show()
        app.processEvents()
        return SplashHandle(widget)
    except Exception:  # noqa: BLE001 - 启动画面画不出来也不能挡主程序
        return None
